from __future__ import annotations
import subprocess
import tempfile
from pathlib import Path
import xml.etree.ElementTree as ET
from .paths import PRODUCT, hidden_run, resolve_python

NS = 'http://schemas.microsoft.com/windows/2004/02/mit/task'


def build_task_xml(root: Path, python: Path, startup: bool) -> str:
    task = ET.Element('Task', {'xmlns': NS, 'version': '1.2'})
    def add(parent, tag, text=None, **attrs):
        el = ET.SubElement(parent, tag, attrs)
        el.text = text
        return el
    add(add(task, 'RegistrationInfo'), 'Description', f'{PRODUCT}: {root}')
    triggers = add(task, 'Triggers')
    if startup:
        boot = add(triggers, 'BootTrigger')
        add(boot, 'Enabled', 'true')
        add(boot, 'Delay', 'PT15S')
    principal = add(add(task, 'Principals'), 'Principal', id='Author')
    add(principal, 'UserId', 'S-1-5-18')
    add(principal, 'RunLevel', 'HighestAvailable')
    settings = add(task, 'Settings')
    for key, value in {'MultipleInstancesPolicy': 'IgnoreNew',
                       'DisallowStartIfOnBatteries': 'false', 'StopIfGoingOnBatteries': 'false',
                       'StartWhenAvailable': 'true', 'ExecutionTimeLimit': 'PT0S', 'Enabled': 'true'}.items():
        add(settings, key, value)
    action = add(add(task, 'Actions', Context='Author'), 'Exec')
    add(action, 'Command', str(python))
    add(action, 'Arguments', subprocess.list2cmdline([
        str(root / 'tools/server_manage.py'), 'supervise', '--root', str(root)]))
    add(action, 'WorkingDirectory', str(root))
    return '<?xml version="1.0" encoding="UTF-16"?>\n' + ET.tostring(task, encoding='unicode')


def validate_task_owner(xml: str, root: Path) -> None:
    tree = ET.fromstring(xml)
    ns = {'t': NS}
    wd = tree.findtext('.//t:WorkingDirectory', namespaces=ns)
    command = tree.findtext('.//t:Command', default='', namespaces=ns).strip('"')
    legacy = Path(command).name.lower() == 'start_server_daemon.bat'
    owner = Path(wd) if wd else Path(command).parent if legacy else None
    if owner is None or owner.resolve() != root.resolve():
        raise ValueError('现有自启动任务属于其他目录，请先在原目录卸载自启动。')


def query_task() -> str | None:
    import win32com.client
    service = win32com.client.Dispatch('Schedule.Service')
    service.Connect()
    try:
        return service.GetFolder('\\').GetTask(PRODUCT).Xml
    except Exception as exc:
        info = getattr(exc, 'excepinfo', None)
        if (getattr(exc, 'hresult', 0) & 0xffffffff) == 0x80070002 or (info and (info[-1] & 0xffffffff) == 0x80070002):
            return None
        raise


def run_task_action(action: str, root: Path, startup: bool = True) -> dict:
    existing = query_task()
    if existing:
        validate_task_owner(existing, root)
    if action == 'status':
        return {'ok': True, 'registered': existing is not None}
    if action == 'register':
        with tempfile.TemporaryDirectory(prefix='classroom-task-') as directory:
            path = Path(directory) / 'task.xml'
            path.write_text(build_task_xml(root, resolve_python(root), startup), encoding='utf-16')
            result = hidden_run(['schtasks.exe', '/Create', '/TN', PRODUCT, '/XML', str(path), '/F'])
    elif action in ('start', 'remove'):
        if not existing:
            if action == 'remove':
                return {'ok': True, 'registered': False}
            raise RuntimeError('自启动任务尚未注册，请先安装。')
        args = ['/Run'] if action == 'start' else ['/Delete', '/F']
        result = hidden_run(['schtasks.exe', *args, '/TN', PRODUCT])
    else:
        raise ValueError(action)
    if result.returncode:
        raise RuntimeError(f'任务操作失败 ({result.returncode}): {result.stderr or result.stdout}')
    return {'ok': True, 'registered': action != 'remove'}
