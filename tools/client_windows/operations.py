"""Windows integration, isolated so tests never touch actual services."""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time


def command(args, check=True):
    # NSSM writes UTF-16LE to redirected pipes; locale decoding corrupts
    # SERVICE_RUNNING and installation paths (and can fail on Chinese output).
    encoding = 'utf-16-le' if Path(args[0]).name.lower() == 'nssm.exe' else None
    return subprocess.run([str(x) for x in args], check=check, capture_output=True, text=True,
                          encoding=encoding, errors='replace',
                          creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), timeout=90)


class WindowsOperations:
    def validate_owner(self, root):
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SYSTEM\CurrentControlSet\Services\ClassroomControlClient\Parameters') as key:
                owner = winreg.QueryValueEx(key, 'AppDirectory')[0]
        except FileNotFoundError:
            return
        if Path(owner).resolve() != root.resolve():
            raise ValueError('Existing client service belongs to another installation')

    def watchdog(self, root):
        source = Path(__file__).resolve().parents[2] / 'watchdog.py'
        spec = importlib.util.spec_from_file_location('_installer_watchdog', source)
        module = importlib.util.module_from_spec(spec)
        # PyArmor resolves the executing module through sys.modules. Without
        # registration its exports are absent despite exec_module succeeding.
        previous = sys.modules.get(spec.name)
        sys.modules[spec.name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            if previous is None:
                sys.modules.pop(spec.name, None)
            else:
                sys.modules[spec.name] = previous
            raise
        module.BASE_DIR = root
        module.MAIN_SCRIPT = root / 'main_new.py'
        module.WATCHDOG_SCRIPT = root / 'watchdog.py'
        module.GUARDIAN_SCRIPT = root / 'guardian_task.py'
        module.PYTHON_EXE = str(root / 'runtime/python.exe')
        module.NSSM_EXE = root / 'tools/nssm.exe'
        return module

    def stop(self, root):
        wd = self.watchdog(root)
        nssm = root / 'tools/nssm.exe'
        owner = command([nssm, 'get', wd.SERVICE_NAME, 'AppDirectory'], check=False) if nssm.exists() else None
        if owner and owner.returncode == 0 and Path(owner.stdout.strip()).resolve() != root.resolve():
            raise ValueError('Existing client service belongs to another installation')
        wd.pause_watchdog()
        wd.unlock_service()
        wd._remove_guardian_artifacts()
        if owner and owner.returncode == 0:
            command([nssm, 'stop', wd.SERVICE_NAME], check=False)
        elif not nssm.exists():
            command(['sc.exe', 'stop', wd.SERVICE_NAME], check=False)
        # Match exact script paths; never terminate other Python applications.
        # Filter by process name first to avoid opening/reading PEB of all system processes.
        import psutil
        targets = {(root / rel).resolve() for rel in ('main_new.py', 'watchdog.py', 'guardian_task.py', 'client/secure_agent/__main__.py')}
        for process in psutil.process_iter(['pid', 'name']):
            info = process.info
            pid = getattr(process, 'pid', info.get('pid', 0))
            if pid == os.getpid() or 'python' not in (info.get('name') or '').lower():
                continue
            try:
                cmdline = info['cmdline'] if 'cmdline' in info else process.cmdline()
                cwd = info['cwd'] if 'cwd' in info else process.cwd()
                def script_path(arg):
                    path = Path(arg)
                    return path.resolve() if path.is_absolute() else (Path(cwd) / path).resolve() if cwd else None
                if any(script_path(arg) in targets for arg in (cmdline or [])[1:] if arg and not arg.startswith('-')):
                    process.kill()
                    process.wait(timeout=15)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                if process.is_running():
                    raise

    def configure(self, root):
        wd = self.watchdog(root)
        nssm = root / 'tools/nssm.exe'
        status = command([nssm, 'get', wd.SERVICE_NAME, 'Application'], check=False)
        if status.returncode:
            command([nssm, 'install', wd.SERVICE_NAME, root / 'runtime/python.exe'])
        values = {
            'Application': str(root / 'runtime/python.exe'),
            'AppParameters': '"' + str(root / 'watchdog.py') + '"',
            'AppDirectory': str(root),
            'Start': 'SERVICE_AUTO_START',
            'ObjectName': 'LocalSystem',
            'DisplayName': wd.SERVICE_DISPLAY_NAME,
            'AppExit': ['Default', 'Restart'],
            'AppRestartDelay': '5000',
        }
        for key, value in values.items():
            command([nssm, 'set', wd.SERVICE_NAME, key, *(value if isinstance(value, list) else [value])])
        from .security import protect_tree
        protect_tree(root, users_read=True, fresh_top_dirs=('runtime',))
        # Main keeps the SYSTEM token, including when its GUI is in a user session.
        # Explicitly remove legacy broad write grants from client-owned state.
        for folder in (wd.LOG_DIR, Path(os.environ.get('PROGRAMDATA', r'C:\ProgramData')) / 'NetGuard'):
            protect_tree(folder, users_read=False)
        wd._enable_software_sas()

    def start(self, root):
        wd = self.watchdog(root)
        wd.PAUSE_FLAG.unlink(missing_ok=True)
        command([root / 'tools/nssm.exe', 'start', wd.SERVICE_NAME])
        for _ in range(50):
            status = command([root / 'tools/nssm.exe', 'status', wd.SERVICE_NAME], check=False)
            if status.returncode == 0 and 'SERVICE_RUNNING' in status.stdout:
                wd._apply_resilience_hardening()
                return
            time.sleep(0.2)
        raise RuntimeError('Client watchdog failed to start')

    def unregister(self, root):
        wd = self.watchdog(root)
        wd._remove_guardian_artifacts()
        status = command(['sc.exe', 'query', wd.SERVICE_NAME], check=False)
        if status.returncode == 0:
            wd.unlock_service()
            command([root / 'tools/nssm.exe', 'remove', wd.SERVICE_NAME, 'confirm'])

    def cleanup_network(self, root):
        from netguard.platform.windows import restore_all_system_changes
        result = restore_all_system_changes()
        if not result.get('fully_cleared', False):
            raise RuntimeError('Network settings could not be fully restored; removal stopped')
        from netguard.platform.ca import uninstall_root_from_system, uninstall_root_from_firefox
        from netguard.platform.ca import _is_root_ca_in_system_store
        if _is_root_ca_in_system_store() and not uninstall_root_from_system():
            raise RuntimeError('Client CA certificate removal failed')
        uninstall_root_from_firefox()

    def delete_data(self, root):
        # Only these two product-owned data trees; never their shared parent.
        from .deployment import assert_no_reparse_tree, safe_child
        programdata = Path(os.environ.get('PROGRAMDATA', r'C:\ProgramData'))
        for rel in ('NetGuard', 'ClassroomControl/client'):
            folder = safe_child(programdata, rel)
            if folder.exists():
                assert_no_reparse_tree(programdata, folder)
                shutil.rmtree(folder)
        for name in ('announce_board.db', 'announce_board.db-wal', 'announce_board.db-shm'):
            safe_child(root, name).unlink(missing_ok=True)
