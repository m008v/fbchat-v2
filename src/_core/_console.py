"""Console output helpers that preserve diagnostics on legacy encodings."""

from __future__ import annotations

import sys
from typing import TextIO


def configure_utf8_console() -> None:  # Bật UTF-8 cho đầu ra nếu được hỗ trợ.
    """Use UTF-8 for CLI entry points without breaking custom output streams."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if not callable(reconfigure):
            continue
        try:
            reconfigure(encoding="utf-8", errors="backslashreplace")
        except (OSError, ValueError):
            # Embedded runtimes may expose reconfigure but reject mutations.
            continue


def safe_print(
    message: object, *, file: TextIO | None = None
) -> None:  # In an toàn khi đầu ra thiếu ký tự.
    """Print text while escaping characters unsupported by the output stream."""
    target = file if file is not None else sys.stdout
    text = str(message)
    try:
        print(text, file=target)
    except UnicodeEncodeError:
        encoding = target.encoding or "utf-8"
        safe_text = text.encode(encoding, errors="backslashreplace").decode(
            encoding, errors="replace"
        )
        print(safe_text, file=target)
