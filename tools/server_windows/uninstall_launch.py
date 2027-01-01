"""Defer interactive uninstall handoff until Inno releases its .dat file."""
import argparse
import ctypes
from ctypes import wintypes
from pathlib import Path
import subprocess


def wait_for_exit(pid: int) -> None:
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x00100000, False, pid)
    if not handle:
        if ctypes.get_last_error() == 87:  # The process already exited.
            return
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if kernel.WaitForSingleObject(handle, 60000) != 0:
            raise RuntimeError('卸载入口未退出，请稍后重试')
    finally:
        kernel.CloseHandle(handle)


def relaunch(uninstaller: Path, pid: int) -> None:
    wait_for_exit(pid)
    subprocess.Popen([str(uninstaller), '/SILENT', '/CLASSROOMUI', '/NORESTART'],
                     cwd=uninstaller.parent, creationflags=subprocess.CREATE_NO_WINDOW,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--uninstaller', type=Path, required=True)
    ap.add_argument('--wait-pid', type=int, required=True)
    args = ap.parse_args()
    try:
        relaunch(args.uninstaller.resolve(), args.wait_pid)
    except Exception as exc:
        ctypes.windll.user32.MessageBoxW(None, str(exc), '无法打开卸载程序', 0x10)
        raise SystemExit(1)
