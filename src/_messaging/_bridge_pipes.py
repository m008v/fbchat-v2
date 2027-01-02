"""Đọc stderr và đóng các pipe của từng tiến trình bridge."""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from typing import IO

from _core._console import safe_print
from _messaging._bridge_redaction import _redact_bridge_text


def drain_stderr(
    proc: subprocess.Popen[bytes],
    *,
    stop_event: threading.Event,
    log_stderr: bool,
    chunk_size: int,
    line_limit: int,
) -> None:  # Đọc liên tục để stderr không đầy và chặn bridge.
    """Đọc liên tục để bridge không kẹt khi pipe đầy, kể cả lúc tắt log."""
    assert proc.stderr is not None
    pending = bytearray()
    discarding = False
    while True:
        try:
            chunk = proc.stderr.read(chunk_size)
        except (OSError, ValueError):
            # Đóng pipe trong shutdown có thể đánh thức reader bằng lỗi.
            if log_stderr and not stop_event.is_set():
                safe_print(
                    "[bridge stderr] read failed (details hidden)", file=sys.stderr
                )
            return
        if not chunk:
            break
        if not log_stderr:
            continue

        start = 0
        while start < len(chunk):
            newline = chunk.find(b"\n", start)
            end = len(chunk) if newline < 0 else newline
            if not discarding:
                if len(pending) + end - start > line_limit:
                    pending.clear()
                    discarding = True
                    # Không log prefix/tail: secret có thể nằm qua ranh giới
                    # chunk hoặc là field của một JSON line chưa hoàn chỉnh.
                    safe_print(
                        "[bridge stderr] discarded oversized log line (content hidden)",
                        file=sys.stderr,
                    )
                else:
                    pending.extend(chunk[start:end])
            if newline < 0:
                break
            if not discarding:
                _log_stderr_line(pending)
            pending.clear()
            discarding = False
            start = newline + 1

    if pending and not discarding:
        _log_stderr_line(pending)


def _log_stderr_line(raw: bytearray) -> None:  # Che thông tin nhạy cảm trong stderr.
    # Decode cả dòng để không làm hỏng UTF-8 bị chia giữa hai lần đọc.
    line = raw.decode("utf-8", errors="replace").rstrip()
    try:
        redacted = _redact_bridge_text(line)
    except RecursionError:
        # JSON lồng quá sâu vẫn có thể nhỏ hơn giới hạn byte của dòng.
        redacted = "discarded malformed log line (content hidden)"
    safe_print(f"[bridge stderr] {redacted}", file=sys.stderr)


def _close_pipe(pipe: IO[bytes] | None) -> None:  # Đóng pipe và chỉ ghi tên lỗi.
    if pipe is None or not hasattr(pipe, "close"):
        return
    try:
        pipe.close()
    except OSError as exc:
        safe_print(
            f"[bridge] pipe close failed ({type(exc).__name__})", file=sys.stderr
        )


def request_eof(
    proc: subprocess.Popen[bytes],
    write_lock: threading.Lock,
    *,
    lock_timeout: float,
    exit_timeout: float,
) -> bool:  # Đóng stdin giữa các lượt ghi rồi chờ bridge thoát.
    """Stop input between RPC writes. A blocked writer requires termination."""
    if not write_lock.acquire(timeout=lock_timeout):
        return False
    try:
        _close_pipe(proc.stdin)
    finally:
        write_lock.release()
    try:
        proc.wait(timeout=exit_timeout)
    except subprocess.TimeoutExpired:
        return False
    return True


def close_process_pipes(
    proc: subprocess.Popen[bytes], workers: Sequence[threading.Thread]
) -> None:  # Chờ các luồng trong giới hạn rồi đóng các pipe.
    # Allow the readers to drain complete responses and the last stderr line.
    # Never wait under the bridge state lock or join a callback's own thread.
    deadline = time.monotonic() + 1.0
    for worker in workers:
        if worker is not threading.current_thread():
            worker.join(timeout=max(0.0, deadline - time.monotonic()))
    for pipe in (proc.stdin, proc.stdout, proc.stderr):
        _close_pipe(pipe)
