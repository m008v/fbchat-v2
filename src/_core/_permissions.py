"""Tạo và bảo vệ file secret cục bộ theo cách atomic."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import tempfile
from pathlib import Path
from typing import Any


def _private_acl_environment(path: Path) -> dict[str, str]:  # Lập môi trường đặt ACL.
    """Tạo environment tối thiểu cho Windows PowerShell ACL script.

    PowerShell 7 thêm module path riêng vào ``PSModulePath``. Nếu chuyển nguyên
    giá trị đó sang Windows PowerShell 5.1, module ``Microsoft.PowerShell.Security``
    có thể không được nạp và ``Get-Acl``/``Set-Acl`` sẽ biến mất. Bỏ biến này để
    tiến trình con tự dựng module path đúng với runtime của chính nó.
    """
    acl_env = {
        key: value
        for key, value in os.environ.items()
        if key.casefold() != "psmodulepath"
    }
    acl_env["FBCHAT_PRIVATE_FILE"] = str(path.resolve())
    return acl_env


def set_private_file_permissions(path: Path) -> None:  # Giới hạn quyền truy cập tệp.
    """Giới hạn quyền đọc file cho user hiện tại và SYSTEM trên Windows."""
    if os.name != "nt":
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
        return

    acl_env = _private_acl_environment(path)
    acl_script = r"""
$ErrorActionPreference = 'Stop'
$targetPath = $env:FBCHAT_PRIVATE_FILE
$currentSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
$systemSid = New-Object System.Security.Principal.SecurityIdentifier('S-1-5-18')
$acl = Get-Acl -LiteralPath $targetPath
$allowed = @($currentSid.Value, $systemSid.Value)
$present = @{}
$isPrivate = $acl.AreAccessRulesProtected
foreach ($rule in $acl.Access) {
    $sid = $rule.IdentityReference.Translate(
        [System.Security.Principal.SecurityIdentifier]
    ).Value
    $present[$sid] = $true
    $hasFullControl = (($rule.FileSystemRights -band
        [System.Security.AccessControl.FileSystemRights]::FullControl) -eq
        [System.Security.AccessControl.FileSystemRights]::FullControl)
    if (($allowed -notcontains $sid) -or
        ($rule.AccessControlType -ne
            [System.Security.AccessControl.AccessControlType]::Allow) -or
        (-not $hasFullControl)) {
        $isPrivate = $false
    }
}
foreach ($sid in $allowed) {
    if (-not $present.ContainsKey($sid)) {
        $isPrivate = $false
    }
}
if ($isPrivate) {
    exit 0
}

$acl.SetAccessRuleProtection($true, $false)
foreach ($identity in @(
    $acl.Access |
        ForEach-Object { $_.IdentityReference } |
        Sort-Object Value -Unique
)) {
    $acl.PurgeAccessRules($identity)
}
foreach ($sid in @($currentSid, $systemSid)) {
    $rule = New-Object System.Security.AccessControl.FileSystemAccessRule(
        $sid,
        [System.Security.AccessControl.FileSystemRights]::FullControl,
        [System.Security.AccessControl.AccessControlType]::Allow
    )
    [void]$acl.AddAccessRule($rule)
}
Set-Acl -LiteralPath $targetPath -AclObject $acl

$verified = Get-Acl -LiteralPath $targetPath
if (-not $verified.AreAccessRulesProtected) {
    throw 'ACL vẫn còn kế thừa.'
}
foreach ($rule in $verified.Access) {
    $sid = $rule.IdentityReference.Translate(
        [System.Security.Principal.SecurityIdentifier]
    ).Value
    if (($allowed -notcontains $sid) -or
        ($rule.AccessControlType -ne
            [System.Security.AccessControl.AccessControlType]::Allow)) {
        throw "ACL còn principal không được phép: $sid"
    }
}
"""
    result = subprocess.run(
        [
            "powershell.exe",
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            acl_script,
        ],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
        env=acl_env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise PermissionError(
            f"Không thể giới hạn ACL cho {path}: {detail or 'Set-Acl thất bại'}"
        )


def _sync_directory(path: Path) -> None:  # Đồng bộ thư mục xuống đĩa trên POSIX.
    if os.name == "nt":
        return
    directory_fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def create_private_json_file(
    path: Path, template: dict[str, Any]
) -> bool:  # Tạo tệp JSON riêng tư nếu chưa tồn tại.
    """Tạo JSON atomic; trả ``False`` nếu process khác đã tạo trước."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(template, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        set_private_file_permissions(temporary_path)
        try:
            os.link(temporary_path, path)
        except FileExistsError:
            return False
        _sync_directory(path.parent)
        return True
    finally:
        temporary_path.unlink(missing_ok=True)
