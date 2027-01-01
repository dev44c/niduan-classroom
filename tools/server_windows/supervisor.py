from __future__ import annotations
import contextlib
import json
import os
import ssl
import subprocess
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
import psutil
from .paths import config, control_dir, AlreadyRunningError
from .state import read_state, write_state


def iter_python_processes(*, include_create_time: bool = False):
    """Yield (pid, cmdline, cwd, create_time) while avoiding cross-process PEB reads on non-Python processes."""
    for p in psutil.process_iter(['pid', 'name']):
        try:
            info = p.info
            if 'cmdline' in info:
                # Preserve direct compatibility with mocked process objects in unit tests.
                yield (
                    getattr(p, 'pid', info.get('pid', 0)),
                    info.get('cmdline') or [],
                    info.get('cwd') or '',
                    info.get('create_time', 0.0),
                )
                continue
            name = (info.get('name') or '').lower()
            if 'python' not in name:
                continue
            yield (
                p.pid,
                p.cmdline() or [],
                p.cwd() or '',
                p.create_time() if include_create_time else 0.0,
            )
        except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
            continue


def restart_allowed(code: int, failures: int, stopping: bool) -> bool:
    return not stopping and (code == 42 or (code != 0 and failures < 3))


def healthy_response(value: dict, launched: float) -> bool:
    try:
        return value.get('ok') is True and bool(value.get('instance_id')) and float(value['started_at']) >= launched - 1
    except (ValueError, TypeError, KeyError):
        return False


def verified_process(pid: int, created: float) -> psutil.Process | None:
    if not pid or pid <= 0 or not created:
        return None
    try:
        process = psutil.Process(pid)
        return process if abs(process.create_time() - created) < 0.01 else None
    except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError):
        return None


def owns_listener(pid: int, port: int) -> bool:
    try:
        return any(c.status == psutil.CONN_LISTEN and c.laddr.port == port
                   for c in psutil.Process(pid).net_connections(kind='tcp'))
    except (psutil.Error, OSError):
        return False


def probe(root: Path, pid: int, launched: float) -> dict | None:
    from .desktop import management_url
    url = management_url(config(root))
    port = urllib.parse.urlsplit(url).port
    if not owns_listener(pid, port):
        return None
    # Local probe of our own PID's listener; accept self-signed local TLS only here.
    context = ssl._create_unverified_context()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context))
    try:
        with opener.open(url + '/api/system/restart-status', timeout=2) as response:
            value = json.loads(response.read(16384))
        return value if healthy_response(value, launched) else None
    except (OSError, ValueError):
        return None


def terminate(process: psutil.Process) -> None:
    children = process.children(recursive=True)
    for p in [*reversed(children), process]:
        with contextlib.suppress(psutil.NoSuchProcess):
            p.terminate()
    _, alive = psutil.wait_procs([process, *children], timeout=10)
    for p in alive:
        p.kill()
    _, alive = psutil.wait_procs(alive, timeout=5)
    if alive:
        raise RuntimeError('无法停止本实例进程，请查看日志后重试。')


def stop_server(root: Path, timeout: float = 30) -> None:
    folder = control_dir(root)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'stop').touch()
    state = read_state(root)
    process = verified_process(state.get('supervisor_pid', 0), state.get('supervisor_created', 0))
    if process:
        try:
            process.wait(timeout)
        except psutil.TimeoutExpired:
            terminate(process)
    # Legacy foreground/task instances have no state; match both command and cwd.
    resolved_root = root.resolve()
    for p in psutil.process_iter(['pid', 'name']):
        try:
            info = p.info
            pid = getattr(p, 'pid', info.get('pid', 0))
            if pid == os.getpid():
                continue
            if 'cmdline' in info:
                args = info.get('cmdline') or []
                cwd = info.get('cwd') or ''
            else:
                if 'python' not in (info.get('name') or '').lower():
                    continue
                args = p.cmdline() or []
                cwd = p.cwd() or ''
            owned = 'server.app' in args and bool(cwd) and Path(cwd).resolve() == resolved_root
        except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
            continue
        if owned:
            terminate(p)


def wait_ready(root: Path, timeout: float = 90, since: float = 0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = read_state(root)
        if state.get('updated_at', 0) >= since:
            process = verified_process(state.get('pid', 0), state.get('created', 0))
            if state.get('status') == 'ready' and process and probe(root, process.pid, state['launched']):
                return state
            if state.get('status') == 'failed':
                raise RuntimeError(state.get('message', '服务端启动失败') + f'；日志：{control_dir(root) / "server.log"}')
        time.sleep(0.25)
    raise TimeoutError(f'服务端启动超时；日志：{control_dir(root) / "server.log"}')


def run_server(root: Path, python: Path) -> int:
    import msvcrt
    folder = control_dir(root)
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / 'instance.lock').open('a+b') as lock:
        try:
            # Windows locks mandatory byte ranges: reading the first byte of an
            # existing instance's lock also fails, before locking() is reached.
            if os.fstat(lock.fileno()).st_size == 0:
                lock.write(b'0')
                lock.flush()
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise AlreadyRunningError('服务端已在运行。')
        stop = folder / 'stop'
        stop.unlink(missing_ok=True)
        failures = 0
        while True:
            launched = time.time()
            state = {'instance': uuid.uuid4().hex, 'status': 'starting', 'launched': launched,
                     'supervisor_pid': os.getpid(), 'supervisor_created': psutil.Process().create_time()}
            write_state(root, state)
            log = folder / 'server.log'
            if log.exists() and log.stat().st_size > 5 * 1024 * 1024:
                os.replace(log, folder / 'server.previous.log')
            env = dict(os.environ, CLASSROOM_WINDOWS_SUPERVISED='1', PYTHONUTF8='1', PYTHONUNBUFFERED='1')
            with log.open('ab', buffering=0) as output:
                child = subprocess.Popen([str(python), '-m', 'server.app'], cwd=root, env=env,
                                         stdout=output, stderr=subprocess.STDOUT, creationflags=0x08000000)
                state.update(pid=child.pid, created=psutil.Process(child.pid).create_time())
                write_state(root, state)
                ready = False
                timed_out = False
                while child.poll() is None:
                    if stop.exists():
                        p = verified_process(child.pid, state['created'])
                        if p:
                            terminate(p)
                        break
                    if not ready:
                        health = probe(root, child.pid, launched)
                        if health:
                            ready = True
                            state.update(status='ready', server_instance=health['instance_id'])
                            write_state(root, state)
                        elif time.time() - launched > 90:
                            timed_out = True
                            terminate(psutil.Process(child.pid))
                            break
                    time.sleep(0.25 if not ready else 0.5)
                code = child.wait()
            if stop.exists() or code == 0:
                state.update(status='stopped')
                write_state(root, state)
                return 0
            if code != 42:
                state.update(status='failed', message='服务端启动超时' if timed_out else f'服务端退出，代码 {code}；请查看启动日志。')
                write_state(root, state)
            if not restart_allowed(code, failures, stop.exists()):
                return code or 1
            if code != 42:
                failures += 1
            for _ in range(10):
                if stop.exists():
                    return 0
                time.sleep(0.5)
