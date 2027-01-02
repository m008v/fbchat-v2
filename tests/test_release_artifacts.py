from __future__ import annotations

import io
import stat
import tarfile
import zipfile
from pathlib import Path

import pytest
from scripts.release_artifacts import (
    CHECKSUM_MODULE_MEMBER,
    EXPECTED_BINARY_NAMES,
    bind_checksums,
    collect_binary_digests,
    render_checksum_module,
    unpack_artifacts,
    validate_release_tag,
    verify_distributions,
    verify_manifest,
)


def test_public_namespace_exports_package_and_nested_feature() -> None:
    import fbchat_v2
    from fbchat_v2._features._facebook._get_user_info import func

    assert fbchat_v2.__version__ == "2.4.4"
    assert callable(fbchat_v2.dataGetHome)
    assert callable(fbchat_v2.listeningE2EEEvent)
    assert callable(func)


def _write_binaries(directory: Path) -> dict[str, str]:
    directory.mkdir()
    for index, name in enumerate(sorted(EXPECTED_BINARY_NAMES), start=1):
        (directory / name).write_bytes(f"binary-{index}".encode())
    return collect_binary_digests(directory)


def _write_distributions(dist_dir: Path, checksum_source: str) -> None:
    dist_dir.mkdir()
    with zipfile.ZipFile(dist_dir / "fbchat_v2-2.4.4-py3-none-any.whl", "w") as wheel:
        wheel.writestr(CHECKSUM_MODULE_MEMBER, checksum_source)

    payload = checksum_source.encode()
    with tarfile.open(dist_dir / "fbchat_v2-2.4.4.tar.gz", "w:gz") as sdist:
        info = tarfile.TarInfo(f"fbchat_v2-2.4.4/src/{CHECKSUM_MODULE_MEMBER}")
        info.size = len(payload)
        sdist.addfile(info, io.BytesIO(payload))


def test_unpack_merges_separate_downloads_with_the_same_blob_name(
    tmp_path: Path,
) -> None:
    archives = tmp_path / "archives"
    assets = tmp_path / "assets"
    for group in ("bridge", "python"):
        (archives / group).mkdir(parents=True)
        with zipfile.ZipFile(archives / group / "artifact", "w") as archive:
            archive.writestr(f"{group}.tar.gz", b"\x00\xff")
            archive.writestr(f"SHA256SUMS-{group}", group)

    unpack_artifacts(archives, assets)

    assert {path.name: path.read_bytes() for path in assets.iterdir()} == {
        "bridge.tar.gz": b"\x00\xff",
        "python.tar.gz": b"\x00\xff",
        "SHA256SUMS-bridge": b"bridge",
        "SHA256SUMS-python": b"python",
    }


def test_unpack_rejects_collisions_between_artifacts(tmp_path: Path) -> None:
    archives = tmp_path / "archives"
    archives.mkdir()
    for name in ("first", "second"):
        with zipfile.ZipFile(archives / name, "w") as archive:
            archive.writestr("SHA256SUMS", name)

    with pytest.raises(FileExistsError):
        unpack_artifacts(archives, tmp_path / "assets")
    assert (tmp_path / "assets" / "SHA256SUMS").read_bytes() == b"first"


@pytest.mark.parametrize(
    "name", ["../escape", r"..\escape", "/escape", "dir/file", "link"]
)
def test_unpack_rejects_unsafe_members(tmp_path: Path, name: str) -> None:
    archives = tmp_path / "archives"
    archives.mkdir()
    member = zipfile.ZipInfo(name)
    if name == "link":
        member.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(archives / "artifact.zip", "w") as archive:
        archive.writestr(member, "../escape")

    with pytest.raises(RuntimeError, match="ZIP không hợp lệ"):
        unpack_artifacts(archives, tmp_path / "assets")
    assert not (tmp_path / "escape").exists()
    assert not any((tmp_path / "assets").iterdir())


def test_unpack_rejects_empty_download(tmp_path: Path) -> None:
    archives = tmp_path / "archives"
    archives.mkdir()
    with pytest.raises(RuntimeError, match="Không có file"):
        unpack_artifacts(archives, tmp_path / "assets")


def test_bind_and_verify_final_distributions(tmp_path: Path) -> None:
    binaries = tmp_path / "binaries"
    expected = _write_binaries(binaries)
    module = tmp_path / "source" / "_bridge_checksums.py"
    manifest = binaries / "SHA256SUMS"

    assert bind_checksums(binaries, module, manifest, version="2.4.4") == expected
    assert manifest.read_text(encoding="ascii").splitlines() == [
        f"{digest}  {name}" for name, digest in sorted(expected.items())
    ]

    dist = tmp_path / "dist"
    _write_distributions(dist, module.read_text(encoding="utf-8"))
    wheel, sdist = verify_distributions(
        binaries, dist, version="2.4.4", manifest_path=manifest
    )
    assert wheel.suffix == ".whl"
    assert sdist.name.endswith(".tar.gz")


def test_verify_rejects_checksum_drift(tmp_path: Path) -> None:
    binaries = tmp_path / "binaries"
    digests = _write_binaries(binaries)
    module = tmp_path / "source" / "_bridge_checksums.py"
    manifest = binaries / "SHA256SUMS"
    bind_checksums(binaries, module, manifest, version="2.4.4")
    stale = dict(digests)
    stale[sorted(stale)[0]] = "0" * 64
    dist = tmp_path / "dist"
    _write_distributions(dist, render_checksum_module("2.4.4", stale))

    with pytest.raises(RuntimeError, match="checksum không khớp"):
        verify_distributions(binaries, dist, version="2.4.4", manifest_path=manifest)


def test_verify_manifest_rejects_tampering(tmp_path: Path) -> None:
    binaries = tmp_path / "binaries"
    digests = _write_binaries(binaries)
    manifest = binaries / "SHA256SUMS"
    manifest.write_text(
        "".join(f"{'0' * 64}  {name}\n" for name in sorted(digests)),
        encoding="ascii",
    )

    with pytest.raises(RuntimeError, match="manifest không khớp"):
        verify_manifest(manifest, digests)


def test_collect_binary_digests_requires_exact_platform_set(tmp_path: Path) -> None:
    binaries = tmp_path / "binaries"
    _write_binaries(binaries)
    (binaries / sorted(EXPECTED_BINARY_NAMES)[0]).unlink()
    (binaries / "fbchat-bridge-e2ee-plan9-amd64").write_bytes(b"nope")

    with pytest.raises(RuntimeError, match=r"thiếu:.*thừa:"):
        collect_binary_digests(binaries)


def test_validate_release_tag_requires_exact_project_version() -> None:
    validate_release_tag("v2.4.4", "2.4.4")
    with pytest.raises(RuntimeError, match="không khớp"):
        validate_release_tag("v2.2.1", "2.4.4")
