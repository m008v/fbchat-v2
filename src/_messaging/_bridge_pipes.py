"""Bounded shutdown of one bridge subprocess and its pipe workers."""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from typing import IO

from _core._console import safe_print


def _close_pipe(pipe: IO[bytes] | None) -> None:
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
) -> bool:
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
) -> None:
    # Allow the readers to drain complete responses and the last stderr line.
    # Never wait under the bridge state lock or join a callback's own thread.
    deadline = time.monotonic() + 1.0
    for worker in workers:
        if worker is not threading.current_thread():
            worker.join(timeout=max(0.0, deadline - time.monotonic()))
    for pipe in (proc.stdin, proc.stdout, proc.stderr):
        _close_pipe(pipe)
