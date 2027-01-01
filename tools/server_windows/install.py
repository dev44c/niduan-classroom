"""Installation orchestration; every failure after stop restores the old running state."""
import contextlib
import json
import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from .paths import PRODUCT, config, control_dir, metadata, resolve_python
from .deployment import (
    PROTECTED,
    prepare_update,
    apply_payload,
    rollback_files,
    verify_payload,
    validate_root,
    database_files,
    cleanup_fresh_install,
    cleanup_legacy_recoveries,
)
from .tasks import query_task, validate_task_owner, run_task_action
from .supervisor import stop_server, wait_ready, verified_process, probe, iter_python_processes
from .state import read_state
from .firewall import configure_firewall


def server_is_running(root: Path) -> bool:
    state = read_state(root)
    if verified_process(state.get('pid', 0), state.get('created', 0)):
        return True
    resolved_root = root.resolve()
    for _, cmdline, cwd, _ in iter_python_processes():
        if 'server.app' in cmdline and cwd and Path(cwd).resolve() == resolved_root:
            return True
    return False


def trigger_server_start(root: Path) -> dict:
    state = read_state(root)
    if verified_process(state.get('pid', 0), state.get('created', 0)) and probe(root, state['pid'], state['launched']):
        return dict(state, already_running=True)
    if state.get('status') == 'starting' and verified_process(state.get('supervisor_pid', 0), state.get('supervisor_created', 0)):
        return dict(state, already_starting=True)
    existing = query_task()
    if existing:
        validate_task_owner(existing, root)
        run_task_action('start', root)
        return {'triggered': 'task'}
    python = resolve_python(root)
    subprocess.Popen(
        [str(python), str(root / 'tools/server_manage.py'), 'supervise', '--root', str(root)],
        cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=0x08000000 if os.name == 'nt' else 0,
    )
    return {'triggered': 'process'}


def start_server(root: Path) -> dict:
    state = read_state(root)
    if verified_process(state.get('pid', 0), state.get('created', 0)) and probe(root, state['pid'], state['launched']):
        return dict(state, already_running=True)
    since = time.time()
    run_task_action('start', root)
    return wait_ready(root, since=since)


def restart_previous(root: Path, old_task: str | None, running: bool) -> None:
    if old_task:
        import win32com.client
        scheduler = win32com.client.Dispatch('Schedule.Service')
        scheduler.Connect()
        import xml.etree.ElementTree as ET
        tree = ET.fromstring(old_task)
        ns = {'t': 'http://schemas.microsoft.com/windows/2004/02/mit/task'}
        logon = tree.findtext('.//t:LogonType', default='ServiceAccount', namespaces=ns)
        logon_type = {'S4U': 2, 'InteractiveToken': 3, 'Group': 4, 'ServiceAccount': 5}.get(logon)
        if logon_type is None:
            raise RuntimeError('旧任务需要账户密码，请使用备份的任务 XML 手动恢复。')
        scheduler.GetFolder('\\').RegisterTask(PRODUCT, old_task, 6, None, None, logon_type)
        if running:
            run_task_action('start', root)
    elif running:
        run_task_action('remove', root)
        # Old manual deployment: restore foreground-equivalent hidden startup.
        subprocess.Popen([str(resolve_python(root)), '-m', 'server.app'], cwd=root,
                         creationflags=0x08000000, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        run_task_action('remove', root)
    if running:
        deadline = time.monotonic() + 90
        resolved_root = root.resolve()
        while time.monotonic() < deadline:
            for pid, cmdline, cwd, create_time in iter_python_processes(include_create_time=True):
                if 'server.app' in cmdline and cwd and Path(cwd).resolve() == resolved_root:
                    if probe(root, pid, create_time):
                        return
            time.sleep(0.5)
        raise RuntimeError('旧版文件已恢复，但服务启动验证失败，请查看日志。')


def protect_program(root: Path, payload: Path) -> None:
    """A SYSTEM task must never execute program files writable by ordinary users.

    Set a single protected inheritable DACL on root so Windows propagates ACEs in
    one linear pass instead of re-traversing thousands of files per directory.
    Only pre-existing paths whose inheritance was previously disabled (SE_DACL_PROTECTED)
    need individual unprotection so they also inherit cleanly from root.
    """
    import win32security
    import ntsecuritycon
    system = win32security.CreateWellKnownSid(win32security.WinLocalSystemSid, None)
    admins = win32security.CreateWellKnownSid(win32security.WinBuiltinAdministratorsSid, None)
    users = win32security.CreateWellKnownSid(win32security.WinBuiltinUsersSid, None)
    acl_dir = win32security.ACL()
    inherit_flags = win32security.OBJECT_INHERIT_ACE | win32security.CONTAINER_INHERIT_ACE
    acl_file = win32security.ACL()
    for sid, access in ((system, ntsecuritycon.FILE_ALL_ACCESS), (admins, ntsecuritycon.FILE_ALL_ACCESS),
                        (users, ntsecuritycon.FILE_GENERIC_READ | ntsecuritycon.FILE_GENERIC_EXECUTE)):
        acl_dir.AddAccessAllowedAceEx(win32security.ACL_REVISION, inherit_flags, access, sid)
        acl_file.AddAccessAllowedAceEx(win32security.ACL_REVISION, 0, access, sid)
    win32security.SetNamedSecurityInfo(
        str(root), win32security.SE_FILE_OBJECT,
        win32security.DACL_SECURITY_INFORMATION | win32security.PROTECTED_DACL_SECURITY_INFORMATION,
        None, None, acl_dir, None,
    )
    # web/ and runtime/ were freshly recreated under root and already inherit acl_dir.
    # Only check small remaining paths for legacy SE_DACL_PROTECTED flags.
    candidates: set[Path] = {root / 'server-release.json'}
    for rel in metadata(payload).get('files', ()):
        top = Path(rel).parts[0] if Path(rel).parts else ''
        if top in ('web', 'runtime'):
            continue
        file = root / rel
        candidates.add(file)
        candidates.update(p for p in file.parents if p != root and p.is_relative_to(root))
    for path in sorted(candidates, key=lambda p: len(p.parts)):
        if not path.exists():
            continue
        sd = win32security.GetFileSecurity(str(path), win32security.DACL_SECURITY_INFORMATION)
        if sd.GetSecurityDescriptorControl()[0] & win32security.SE_DACL_PROTECTED:
            win32security.SetNamedSecurityInfo(
                str(path), win32security.SE_FILE_OBJECT,
                win32security.DACL_SECURITY_INFORMATION | win32security.UNPROTECTED_DACL_SECURITY_INFORMATION,
                None, None, acl_dir if path.is_dir() else acl_file, None,
            )


def _sync_notification_autostart(root: Path, startup: bool) -> None:
    """When startup is disabled on install/repair/update, remove any stale HKLM Run entry."""
    if startup or os.name != 'nt':
        return
    with contextlib.suppress(Exception):
        import winreg
        norm_root = os.path.normcase(str(root.resolve()))
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r'Software\Microsoft\Windows\CurrentVersion\Run',
            0, winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY,
        ) as key:
            value, _ = winreg.QueryValueEx(key, 'ClassroomControlServerNotifications')
            if norm_root in os.path.normcase(str(value)):
                winreg.DeleteValue(key, 'ClassroomControlServerNotifications')


def _cleanup_legacy_shortcuts(root: Path) -> None:
    """Remove obsolete '启动服务端' / '管理后台' / '课堂管理服务端' shortcuts owned by root."""
    if os.name != 'nt':
        return
    with contextlib.suppress(Exception):
        import win32com.client
        shell = win32com.client.Dispatch('WScript.Shell')
        norm_root = os.path.normcase(str(root.resolve()))
        common_programs = Path(os.environ.get('PROGRAMDATA', r'C:\ProgramData')) / r'Microsoft\Windows\Start Menu\Programs'
        public_desktop = Path(os.environ.get('PUBLIC', r'C:\Users\Public')) / 'Desktop'
        obsolete = (
            common_programs / '课堂管理服务端' / '启动服务端.lnk',
            common_programs / '课堂管理服务端' / '管理后台.lnk',
            public_desktop / '课堂管理服务端.lnk',
        )
        for lnk in obsolete:
            if not lnk.is_file():
                continue
            shortcut = shell.CreateShortcut(str(lnk))
            combined = ' '.join(filter(None, (shortcut.TargetPath, shortcut.Arguments, shortcut.WorkingDirectory)))
            if norm_root in os.path.normcase(combined):
                lnk.unlink(missing_ok=True)


def _protect_temp_dir(path: Path) -> None:
    """Restrict temporary upgrade snapshots to Administrators and SYSTEM."""
    if os.name != 'nt' or not path.exists():
        return
    with contextlib.suppress(Exception):
        import ntsecuritycon
        import win32security
        system = win32security.CreateWellKnownSid(win32security.WinLocalSystemSid, None)
        admins = win32security.CreateWellKnownSid(win32security.WinBuiltinAdministratorsSid, None)
        inherit = win32security.OBJECT_INHERIT_ACE | win32security.CONTAINER_INHERIT_ACE
        acl = win32security.ACL()
        for sid in (system, admins):
            acl.AddAccessAllowedAceEx(win32security.ACL_REVISION, inherit, ntsecuritycon.FILE_ALL_ACCESS, sid)
        win32security.SetNamedSecurityInfo(
            str(path), win32security.SE_FILE_OBJECT,
            win32security.DACL_SECURITY_INFORMATION | win32security.PROTECTED_DACL_SECURITY_INFORMATION,
            None, None, acl, None,
        )


def deploy(root: Path, payload: Path, startup: bool, report) -> dict:
    report('[10%] 检查发布文件、安装目录与剩余空间')
    incoming = verify_payload(payload)
    validate_root(root)
    previous = metadata(root)
    def version(value):
        parts = tuple(map(int, value.split('.')))
        return parts + (0,) * (4 - len(parts))
    if previous and version(incoming['version']) < version(previous['version']):
        raise ValueError('不允许覆盖安装旧版本')
    existing = query_task()
    if existing:
        validate_task_owner(existing, root)
        import xml.etree.ElementTree as ET
        logon = ET.fromstring(existing).findtext('.//{http://schemas.microsoft.com/windows/2004/02/mit/task}LogonType', '')
        if logon in ('Password', 'InteractiveTokenOrPassword'):
            raise ValueError('旧任务使用密码登录，请先改为 SYSTEM 或 S4U 后升级，以保证失败时可以自动恢复。')
    running = server_is_running(root)
    has_retained_state = root.exists() and (
        (root / '.server-control/retained-installation.json').is_file()
        or bool(database_files(root))
        or any((root / name).is_file() for name in PROTECTED)
    )
    has_existing = bool(previous) or (root / 'server/app.py').is_file() or bool(existing) or running or has_retained_state
    required = sum((payload / rel).stat().st_size for rel in incoming.get('files', ()))
    if has_existing and root.exists():
        # web/ and runtime/ are moved in-place on the same volume; only small files and DBs need extra space.
        required += sum(
            p.stat().st_size for p in root.rglob('*')
            if p.is_file() and p.relative_to(root).parts[0] not in ('data', 'runtime', 'web')
        )
        required += sum(p.stat().st_size for p in database_files(root))
    volume = root
    while not volume.exists():
        volume = volume.parent
    if shutil.disk_usage(volume).free < required + 512 * 1024 * 1024:
        raise RuntimeError('磁盘剩余空间不足，无法安全完成安装。')

    recovery = (root.resolve().parent / ('.' + root.resolve().name + '.upgrade-tmp-' + uuid.uuid4().hex[:10])) if has_existing else None
    prepared = False
    modified = False
    try:
        if has_existing and recovery is not None:
            if bool(previous) or (root / 'server/app.py').is_file() or bool(existing) or running:
                report('[20%] 停止现有服务端并创建临时回滚保护')
                stop_server(root)
                control_dir(root).mkdir(parents=True, exist_ok=True)
                (control_dir(root) / 'notify-stop').touch()
            else:
                report('[20%] 检测到保留数据，正在创建临时回滚保护')
            prepare_update(
                root, payload, recovery,
                release=incoming if 'files' in incoming else None,
                move_trees=True,
            )
            _protect_temp_dir(recovery)
            prepared = True
            if existing:
                (recovery / 'previous-task.xml').write_text(existing, encoding='utf-16')
            (recovery / 'previous-state.json').write_text(
                json.dumps({'running': running, 'had_task': existing is not None}), encoding='utf-8')
        modified = True
        report('[45%] 首次安装：部署服务端程序、运行时与前端资源' if not has_existing else '[45%] 部署新版程序、运行时与前端资源')
        apply_payload(root, payload, release=incoming if 'files' in incoming else None)
        report('[65%] 设置安装目录安全权限')
        protect_program(root, payload)
        report('[75%] 配置 Windows 防火墙局域网规则')
        with configure_firewall(root):
            report('[82%] 配置服务端任务计划')
            run_task_action('register', root, startup)
            _sync_notification_autostart(root, startup)
            if previous or existing:
                _cleanup_legacy_shortcuts(root)
            report('[90%] 正在启动并验证服务端')
            start_server(root)
            if has_existing:
                with contextlib.suppress(OSError):
                    (control_dir(root) / 'notify-stop').unlink(missing_ok=True)
        if recovery is not None and recovery.exists():
            report('[96%] 清理临时升级文件')
            shutil.rmtree(recovery, ignore_errors=True)
        cleanup_legacy_recoveries(root)
        report('[100%] 安装完成，服务端已启动')
        return {'needs_license': False}
    except Exception as original:
        try:
            if not has_existing:
                if modified:
                    report('首次安装失败，正在清理未完成的安装文件')
                    with contextlib.suppress(Exception):
                        stop_server(root)
                    with contextlib.suppress(Exception):
                        run_task_action('remove', root)
                    cleanup_fresh_install(root, incoming)
            else:
                if modified and prepared and recovery is not None:
                    report('操作失败，正在恢复旧版程序和数据库')
                    stop_server(root)
                    rollback_files(root, recovery)
                restart_previous(root, existing, running)
                with contextlib.suppress(OSError):
                    (control_dir(root) / 'notify-stop').unlink(missing_ok=True)
                # Only remove recovery if no moved production trees are stranded inside it.
                if recovery is not None and recovery.exists():
                    stranded = any(
                        (recovery / 'files' / tree).exists() and not (root / tree).exists()
                        for tree in ('web', 'runtime')
                    )
                    if not stranded:
                        shutil.rmtree(recovery, ignore_errors=True)
                report('已恢复原部署状态。' if prepared else '回滚保护未完成，未替换程序；已恢复原运行状态。')
        except Exception as recovery_error:
            hint = f'。临时恢复现场保留：{recovery}' if (recovery is not None and recovery.exists()) else ''
            raise RuntimeError(f'安装失败：{original}；恢复也失败：{recovery_error}{hint}') from recovery_error
        raise
