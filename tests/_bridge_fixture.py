from __future__ import annotations

import sys
import textwrap
from pathlib import Path


def write_bridge_script(script: Path, source: str) -> tuple[str, ...]:
    script.write_text(textwrap.dedent(source), encoding="utf-8")
    executable = sys.executable
    if sys.platform == "win32":
        # Launcher của venv trên Windows tạo tiến trình con. Chạy trực tiếp
        # Python để bridge có thể dừng đúng PID của fixture chỉ dùng stdlib.
        executable = getattr(sys, "_base_executable", None) or sys.executable
    return (executable, "-u", str(script))
