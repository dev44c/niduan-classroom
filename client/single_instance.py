"""Cross-platform single-instance lock.

Windows: Named mutex (Global\\<name>), consistent with existing main_new.py behavior.
Linux:   flock on {tempdir}/classroom_locks/<name>.lock.

Acquire returns a handle (must be held to maintain the lock); returns None if already held.
"""
from __future__ import annotations

import os
import sys
import tempfile


def acquire(name: str):
    """Acquire a cross-platform lock by name.

    Args:
        name: Lock name (e.g., "classroom_client_main")

    Returns:
        A handle (tuple) if lock acquired successfully.
        None if lock is already held by another process.
    """
    if sys.platform == "win32":
        import ctypes
        mutex = ctypes.windll.kernel32.CreateMutexW(None, False, f"Global\\{name}")
        if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            ctypes.windll.kernel32.CloseHandle(mutex)
            return None
        return ("win", mutex)
    # POSIX
    import fcntl
    lock_dir = os.path.join(tempfile.gettempdir(), "classroom_locks")
    os.makedirs(lock_dir, exist_ok=True)
    path = os.path.join(lock_dir, f"{name}.lock")
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return ("posix", fd)


def release(handle) -> None:
    """Release a lock acquired via acquire().

    Args:
        handle: The handle returned by acquire(). Safe to call with None.
    """
    if not handle:
        return
    kind, h = handle
    try:
        if kind == "win":
            import ctypes
            ctypes.windll.kernel32.CloseHandle(h)
        else:
            import fcntl
            fcntl.flock(h, fcntl.LOCK_UN)
            os.close(h)
    except Exception:
        pass
