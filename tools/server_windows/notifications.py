"""Started by pythonw: never allocate a console for the toast listener."""
from pathlib import Path
import os
import subprocess
import sys


def run_notifications(root: Path) -> subprocess.Popen:
    powershell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    # Exit the pythonw launcher immediately: keeping it alive would lock the
    # installed runtime and race with update/uninstall deleting that runtime.
    return subprocess.Popen(
        [str(powershell), '-NoLogo', '-NoProfile', '-NonInteractive',
         '-ExecutionPolicy', 'Bypass', '-File',
         str(root / 'tools/server_windows/notify.ps1'), '-Root', str(root)],
        cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)


if __name__ == '__main__':
    try:
        run_notifications(Path(sys.argv[1]).resolve())
    except Exception as exc:
        folder = Path(os.environ['LOCALAPPDATA']) / 'ClassroomControl/Logs'
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / 'notifications.log').open('a', encoding='utf-8') as log:
            log.write(f'Notification launcher failed: {exc}\n')
        raise SystemExit(1)
