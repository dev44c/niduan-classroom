"""Plaintext bootstrap: runs even if server imports/integrity checks fail."""
from __future__ import annotations
import argparse
import ctypes
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from contextlib import ExitStack

from server_windows.paths import control_dir, resolve_python, AlreadyRunningError


def _stop_notifications_listener(root: Path) -> None:
    """Stop any running notify.ps1 PowerShell helper for root so .server-control is unlocked."""
    try:
        import psutil
    except Exception:
        return
    norm_root = os.path.normcase(str(root.resolve()))
    for proc in psutil.process_iter(['pid', 'name']):
        try:
            name = (proc.info.get('name') or '').lower()
            if 'powershell' not in name:
                continue
            args = proc.cmdline() or []
            has_script = any(os.path.basename(a).lower() == 'notify.ps1' for a in args)
            if not has_script:
                continue
            matches_root = False
            for idx, arg in enumerate(args):
                if arg.lower() == '-root' and idx + 1 < len(args):
                    try:
                        if os.path.normcase(str(Path(args[idx + 1]).resolve())) == norm_root:
                            matches_root = True
                            break
                    except OSError:
                        pass
            if matches_root:
                proc.terminate()
                proc.wait(timeout=5)
        except Exception:
            continue


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('action', choices=('run', 'install', 'uninstall', 'start', 'trigger-start', 'stop', 'status', 'supervise', 'desktop', 'deploy', 'remove'))
    ap.add_argument('--root', type=Path, default=Path(__file__).resolve().parent.parent)
    ap.add_argument('--payload', type=Path)
    ap.add_argument('--result', type=Path)
    ap.add_argument('--log', type=Path)
    ap.add_argument('--no-startup', action='store_true')
    ap.add_argument('--delete-data', action='store_true')
    ap.add_argument('--route', default='classroomserver:open')
    args = ap.parse_args()
    root = args.root.resolve()
    logs = Path(tempfile.gettempdir()) / 'ClassroomControl-Setup'
    logs.mkdir(parents=True, exist_ok=True)
    log = args.log or logs / f'operation-{os.getpid()}.log'
    log.parent.mkdir(parents=True, exist_ok=True)
    def report(message: str):
        text = time.strftime('%H:%M:%S ') + message
        with log.open('a', encoding='utf-8') as stream:
            stream.write(text + '\n')
        if sys.stdout:
            print(text, flush=True)
    result = {'ok': False, 'log_path': str(log)}
    cleanup = ExitStack()
    elevated = False
    try:
        if args.action in ('install', 'uninstall', 'start', 'trigger-start', 'stop', 'deploy', 'remove') and not ctypes.windll.shell32.IsUserAnAdmin():
            # Preserve return code; do not silently return success after UAC handoff.
            import win32com.shell.shell as shell
            import win32con
            import win32event
            import win32process
            import win32api
            elevated_args = [str(Path(__file__).resolve()), *sys.argv[1:]]
            if not args.log:
                elevated_args.extend(['--log', str(log)])
            info = shell.ShellExecuteEx(fMask=0x40, lpVerb='runas', lpFile=sys.executable,
                                       lpParameters=subprocess.list2cmdline(elevated_args),
                                       nShow=win32con.SW_HIDE)
            try:
                win32event.WaitForSingleObject(info['hProcess'], win32event.INFINITE)
                elevated = True
                if sys.stdout and log.exists():
                    print(log.read_text(encoding='utf-8'), flush=True)
                return win32process.GetExitCodeProcess(info['hProcess'])
            finally:
                win32api.CloseHandle(info['hProcess'])
        if args.action in ('install', 'uninstall', 'start', 'trigger-start', 'stop', 'deploy', 'remove'):
            from server_windows.locking import operation_lock
            cleanup.enter_context(operation_lock())
        from server_windows.tasks import run_task_action, query_task, validate_task_owner
        from server_windows.supervisor import run_server, stop_server, wait_ready
        from server_windows.state import read_state
        from server_windows.desktop import open_desktop
        if args.action == 'desktop':
            if args.route == 'classroomserver:logs':
                os.startfile(control_dir(root) / 'server.log')
            elif args.route == 'classroomserver:open':
                open_desktop(root)
            else:
                raise ValueError('未知桌面入口')
        elif args.action in ('run', 'supervise'):
            return run_server(root, resolve_python(root))
        elif args.action == 'status':
            result.update(run_task_action('status', root), state=read_state(root))
            report(json.dumps(result, ensure_ascii=False))
        elif args.action == 'install':
            report('注册开机启动任务')
            run_task_action('register', root, not args.no_startup)
            from server_windows.install import start_server
            result.update(start_server(root))
        elif args.action == 'start':
            from server_windows.install import start_server
            result.update(start_server(root))
        elif args.action == 'trigger-start':
            from server_windows.install import trigger_server_start
            result.update(trigger_server_start(root))
        elif args.action in ('stop', 'uninstall', 'remove'):
            existing = query_task()
            if existing:
                validate_task_owner(existing, root)
            if args.action == 'remove':
                report('[35%] 正在停止服务端进程')
            stop_server(root)
            if args.action != 'stop':
                if args.action == 'remove':
                    report('[50%] 正在移除开机启动任务')
                run_task_action('remove', root)
            if args.action == 'remove':
                ctrl = control_dir(root)
                if ctrl.exists():
                    (ctrl / 'notify-stop').touch()
                _stop_notifications_listener(root)
                from server_windows.firewall import remove_firewall
                report('[68%] 正在清理本安装创建的局域网防火墙规则')
                remove_firewall(root)
                from server_windows.deployment import remove_installation
                report('[85%] 正在清理服务端程序文件')
                remove_installation(root, args.delete_data)
                report('[100%] 卸载完成')
        elif args.action == 'deploy':
            from server_windows.install import deploy
            result.update(deploy(root, args.payload.resolve(), not args.no_startup, report))
        result['ok'] = True
        report('操作完成')
        return 0
    except Exception as exc:
        if isinstance(exc, AlreadyRunningError):
            result.update(ok=True, already_running=True)
            report(str(exc))
            return 0
        result['message'] = str(exc)
        report('操作失败：' + str(exc))
        with log.open('a', encoding='utf-8') as stream:
            traceback.print_exc(file=stream)
        if args.action in ('run', 'supervise'):
            try:
                from server_windows.state import write_state
                write_state(root, {'status': 'failed', 'instance': str(time.time_ns()),
                                   'message': '服务端启动失败，请查看诊断日志。'})
                shutil.copy2(log, control_dir(root) / 'server.log')
            except OSError:
                pass
        return 1
    finally:
        cleanup.close()
        if args.result and not elevated:
            args.result.parent.mkdir(parents=True, exist_ok=True)
            args.result.write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
        if sys.stdout:
            print('Log:', log, flush=True)


if __name__ == '__main__':
    raise SystemExit(main())
