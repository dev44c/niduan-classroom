"""
双进程互相守护 - watchdog.py

启动链路：
  watchdog.py  ←→  main_new.py
  两个进程互相监控，任一被杀，另一个会在几秒内将其拉起。

用法：
  python watchdog.py                # 启动守护进程（会自动拉起 main_new.py）
  python watchdog.py --install      # 注册为 Windows 服务（需管理员权限）
  python watchdog.py --uninstall    # 卸载 Windows 服务
  python watchdog.py --status       # 查看服务状态

也可由 main_new.py 反向拉起本守护进程。
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

if sys.platform == "win32":
    import ctypes.wintypes as wintypes

BASE_DIR = Path(__file__).resolve().parent
MAIN_SCRIPT = BASE_DIR / "main_new.py"
WATCHDOG_SCRIPT = BASE_DIR / "watchdog.py"
NATIVE_SERVICE_EXE = BASE_DIR / "client" / "native" / "classroom_service.exe"
GATEWAY_PIPE_NAME = r"\\.\pipe\ClassroomControl_Gateway"
LOG_DIR = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "ClassroomControl" / "client"
LOG_FILE = LOG_DIR / "watchdog.log"
# watchdog 拉起 main 时，将 main 的 stdout/stderr 捕获到该文件（含 print + C 扩展 stderr + 崩溃 traceback）
MAIN_STDOUT_LOG = LOG_DIR / "watchdog-main-stdout.log"
# 日志滚转参数（单位：字节）
LOG_MAX_BYTES = 5 * 1024 * 1024
LOG_BACKUP_COUNT = 3
# main 的 stdout/stderr 捕获文件达到该大小时，watchdog 主动截断并转存（Windows 下无法开着写手动滚转）
MAIN_STDOUT_MAX_BYTES = 10 * 1024 * 1024
MAIN_STDOUT_BACKUP_COUNT = 2
PAUSE_FLAG = LOG_DIR / "watchdog_paused"  # 更新时暂停守护的标志文件

def _private_runtime_python() -> str:
    """优先返回安装目录内私有运行时的 python.exe；不存在则回退当前解释器。

    让 watchdog 即使自身仍跑在系统 Python（存量机 nssm 尚未重指）下，也能用
    私有解释器拉起主进程——这是存量平滑迁移的关键。这里**刻意不用 os.execv**
    重定向 watchdog 自身：watchdog 由 nssm 监管，Windows 上的伪 exec（原进程
    退出 + 新进程另起 PID）会被 nssm 当成崩溃而反复重启。watchdog 自身只是纯
    Python 监管逻辑，不 import cp314 专用 .pyd，跑在任意 3.x 解释器下都没问题。"""
    try:
        cand = BASE_DIR / "runtime" / "python.exe"
        if cand.exists():
            return str(cand)
    except Exception:
        pass
    return sys.executable


PYTHON_EXE = _private_runtime_python()
CHECK_INTERVAL = 1          # 秒
RESTART_COOLDOWN = 1        # 两次重启之间最短间隔
MAX_RAPID_RESTARTS = 10     # 快速重启上限，超过后等待更长时间
RAPID_RESTART_WINDOW = 60   # 秒内重启次数超限则冷却
PAUSE_MAX_SEC = 300         # 暂停标志最长有效期（秒），防止遗留

# 远程桌面 Ctrl+Alt+Del(SAS) —— 客户端主进程写请求标志，watchdog(LocalSystem)代发。
# 普通输入注入(SendInput/Interception)无法触发 SAS，必须 SYSTEM 级进程调 sas.dll SendSAS。
SAS_REQUEST_FLAG = LOG_DIR / "send_sas_request"
SAS_DONE_FLAG = LOG_DIR / "send_sas_done"

# 互相识别的环境变量
ENV_WATCHDOG_PID = "CLASSROOM_WATCHDOG_PID"
ENV_MAIN_PID = "CLASSROOM_MAIN_PID"

# --- 日志 ---
LOG_DIR.mkdir(parents=True, exist_ok=True)

# 使用命名 logger 而非 basicConfig，避免被其他进程 import 时污染全局 root logger
log = logging.getLogger("watchdog")


def _setup_watchdog_logging():
    """仅在 watchdog 作为主进程运行时调用，配置文件日志（带滚转）。"""
    if log.handlers:
        return
    log.setLevel(logging.INFO)
    try:
        fh = RotatingFileHandler(
            str(LOG_FILE),
            maxBytes=LOG_MAX_BYTES,
            backupCount=LOG_BACKUP_COUNT,
            encoding="utf-8",
        )
    except Exception:
        # 降级：目录不可写时退回 stderr
        fh = logging.StreamHandler(sys.stderr)
    fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
    log.addHandler(fh)


def _rotate_main_stdout_if_needed():
    """主动检查 watchdog-main-stdout.log 大小，超限则重命名备份（手动滚转）。

    Windows 无法在文件被 main 进程打开写入的情况下重命名；因此只能在 main 退出后
    （即将重新拉起时）做一次切换，这个时机由 start_main_process() 调用。
    """
    try:
        if not MAIN_STDOUT_LOG.exists():
            return
        if MAIN_STDOUT_LOG.stat().st_size < MAIN_STDOUT_MAX_BYTES:
            return
        # 依次 .1→.2、.log→.1，超出保留数量的丢弃
        for i in range(MAIN_STDOUT_BACKUP_COUNT, 0, -1):
            src = MAIN_STDOUT_LOG.with_suffix(f".log.{i}")
            dst = MAIN_STDOUT_LOG.with_suffix(f".log.{i+1}")
            if src.exists():
                if i == MAIN_STDOUT_BACKUP_COUNT:
                    try:
                        src.unlink()
                    except Exception:
                        pass
                else:
                    try:
                        src.replace(dst)
                    except Exception:
                        pass
        try:
            MAIN_STDOUT_LOG.replace(MAIN_STDOUT_LOG.with_suffix(".log.1"))
        except Exception:
            pass
    except Exception:
        pass


def is_process_alive(pid: int) -> bool:
    """检查指定 PID 的进程是否存活"""
    if pid <= 0:
        return False
    try:
        # 使用 OpenProcess 检查进程存在性
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = ctypes.windll.kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION, False, pid
        )
        if handle:
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
        return False
    except Exception:
        return False


# main 进程在 __main__ 入口持有的命名互斥体（见 main_new.py）。watchdog 通过
# 探测互斥体是否被持有来判断"是否还有别的 main 活着"，比基于 PID 的
# is_process_alive 可靠得多：
#   - 跨会话 SYSTEM → user-session 启动的 main，PID 句柄释放有延迟，
#     OpenProcess 在 main 已 sys.exit(0) 之后仍可能返回有效句柄(短暂窗口);
#   - Windows PID 复用快，is_process_alive(PID) 在被复用后会误判为存活;
#   - 跟之前 spawn 的具体 PID 无关，外部启动(start_client.bat / NSSM 接管)
#     的 main 也能被识别到。
MAIN_MUTEX_NAME = "Global\\ClassroomControlClient_SingleInstance"
WATCHDOG_MUTEX_NAME = "Global\\ClassroomControlWatchdog_SingleInstance"
HEADLESS_MUTEX_NAME = "Global\\ClassroomControlClientHeadless_SingleInstance"


def _is_main_mutex_held() -> bool:
    """命名互斥体是否被持有 = 是否还有 main 在跑。"""
    try:
        MUTEX_MODIFY_STATE = 0x0001
        SYNCHRONIZE = 0x00100000
        handle = ctypes.windll.kernel32.OpenMutexW(
            MUTEX_MODIFY_STATE | SYNCHRONIZE, False, MAIN_MUTEX_NAME,
        )
        if handle:
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
        return False
    except Exception:
        return False


def _is_watchdog_mutex_held() -> bool:
    """命名互斥体是否被持有 = 是否还有 watchdog 在跑。与 _is_main_mutex_held 对称。"""
    try:
        MUTEX_MODIFY_STATE = 0x0001
        SYNCHRONIZE = 0x00100000
        handle = ctypes.windll.kernel32.OpenMutexW(
            MUTEX_MODIFY_STATE | SYNCHRONIZE, False, WATCHDOG_MUTEX_NAME,
        )
        if handle:
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
        return False
    except Exception:
        return False


def _is_headless_mutex_held() -> bool:
    """headless 客户端命名互斥体是否被持有 = 是否还有 headless 在跑。
    与 _is_main_mutex_held 对称(只是探测不同的互斥体名)。"""
    try:
        MUTEX_MODIFY_STATE = 0x0001
        SYNCHRONIZE = 0x00100000
        handle = ctypes.windll.kernel32.OpenMutexW(
            MUTEX_MODIFY_STATE | SYNCHRONIZE, False, HEADLESS_MUTEX_NAME,
        )
        if handle:
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
        return False
    except Exception:
        return False


def _get_current_session_id() -> int:
    """获取当前进程所在的会话 ID"""
    try:
        pid = os.getpid()
        session_id = ctypes.wintypes.DWORD(0)
        ctypes.windll.kernel32.ProcessIdToSessionId(pid, ctypes.byref(session_id))
        return session_id.value
    except Exception:
        return -1


def _pid_session(pid: int) -> int:
    """查询指定 PID 所在的会话 ID;非法 pid 或查询失败返回 -1。
    与 _get_current_session_id 同款,但针对任意 PID(用于养子 main 的会话追踪)。"""
    if not pid or pid <= 0:
        return -1
    try:
        sid = ctypes.wintypes.DWORD(0)
        if ctypes.windll.kernel32.ProcessIdToSessionId(pid, ctypes.byref(sid)):
            return sid.value
    except Exception:
        log.debug("ProcessIdToSessionId 失败 (pid=%s)", pid, exc_info=True)
    return -1


def _get_active_console_session() -> int:
    """获取当前活跃的用户桌面会话 ID"""
    try:
        return ctypes.windll.kernel32.WTSGetActiveConsoleSessionId()
    except Exception:
        return -1


def _create_process_in_session(session_id: int, cmd: str, cwd: str, env_pid: int,
                               desktop: str = "winsta0\\default",
                               require_user: bool = True,
                               ui_access: bool = False) -> int | None:
    """
    在指定用户会话中创建具有管理员权限的进程。

    使用当前进程（SYSTEM 服务）的 token，将会话 ID 设置为目标用户会话，
    这样子进程既拥有 SYSTEM/管理员权限，又能在用户桌面显示 GUI。
    同时获取用户 token 用于创建环境变量块，保留用户的环境设置。
    需要 SYSTEM 权限。返回新进程的 PID，失败返回 None。
    """
    kernel32 = ctypes.windll.kernel32
    advapi32 = ctypes.windll.advapi32
    wtsapi32 = ctypes.windll.wtsapi32
    userenv = ctypes.windll.userenv

    HANDLE = wintypes.HANDLE
    DWORD = wintypes.DWORD
    BOOL = wintypes.BOOL
    LPVOID = ctypes.c_void_p

    TOKEN_DUPLICATE = 0x0002
    TOKEN_QUERY = 0x0008
    TOKEN_ASSIGN_PRIMARY = 0x0001
    TOKEN_ADJUST_DEFAULT = 0x0080
    TOKEN_ADJUST_SESSIONID = 0x0100
    SecurityImpersonation = 2
    TokenPrimary = 1
    TokenSessionId = 12
    TokenUIAccess = 26
    CREATE_NO_WINDOW = 0x08000000
    CREATE_UNICODE_ENVIRONMENT = 0x00000400
    HIGH_PRIORITY_CLASS = 0x00000080

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", DWORD), ("lpReserved", ctypes.c_wchar_p),
            ("lpDesktop", ctypes.c_wchar_p), ("lpTitle", ctypes.c_wchar_p),
            ("dwX", DWORD), ("dwY", DWORD),
            ("dwXSize", DWORD), ("dwYSize", DWORD),
            ("dwXCountChars", DWORD), ("dwYCountChars", DWORD),
            ("dwFillAttribute", DWORD), ("dwFlags", DWORD),
            ("wShowWindow", ctypes.c_ushort), ("cbReserved2", ctypes.c_ushort),
            ("lpReserved2", LPVOID), ("hStdInput", HANDLE),
            ("hStdOutput", HANDLE), ("hStdError", HANDLE),
        ]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("hProcess", HANDLE), ("hThread", HANDLE),
            ("dwProcessId", DWORD), ("dwThreadId", DWORD),
        ]

    system_token = HANDLE(0)
    dup_token = HANDLE(0)
    user_token = HANDLE(0)
    env_block = LPVOID(0)

    try:
        # 1. 获取当前进程（SYSTEM）的 token
        if not advapi32.OpenProcessToken(
            kernel32.GetCurrentProcess(),
            TOKEN_DUPLICATE | TOKEN_QUERY,
            ctypes.byref(system_token),
        ):
            log.warning("OpenProcessToken(SYSTEM) failed, err=%d", kernel32.GetLastError())
            return None

        # 2. 复制为 Primary token（子进程将继承 SYSTEM 权限）
        if not advapi32.DuplicateTokenEx(
            system_token,
            TOKEN_ASSIGN_PRIMARY | TOKEN_DUPLICATE | TOKEN_QUERY
            | TOKEN_ADJUST_DEFAULT | TOKEN_ADJUST_SESSIONID,
            None, SecurityImpersonation, TokenPrimary, ctypes.byref(dup_token),
        ):
            log.warning("DuplicateTokenEx failed, err=%d", kernel32.GetLastError())
            return None

        # 3. 将 token 的会话 ID 设为目标用户会话，使进程在用户桌面运行
        sid = DWORD(session_id)
        if not advapi32.SetTokenInformation(
            dup_token, TokenSessionId, ctypes.byref(sid), ctypes.sizeof(DWORD),
        ):
            log.warning("SetTokenInformation(TokenSessionId=%d) failed, err=%d",
                        session_id, kernel32.GetLastError())
            return None

        # RegisterPointerInputTarget requires TokenUIAccess.  Only the main
        # interactive client needs it, so secure/headless helpers keep their
        # original token shape.  Failure is non-fatal: input_lock retains its
        # ordinary topmost-window fallback and logs the registration failure.
        if ui_access:
            enabled = DWORD(1)
            if not advapi32.SetTokenInformation(
                dup_token, TokenUIAccess, ctypes.byref(enabled), ctypes.sizeof(DWORD),
            ):
                log.warning(
                    "SetTokenInformation(TokenUIAccess) failed, err=%d",
                    kernel32.GetLastError(),
                )

        # 4. 获取用户 token 用于创建环境变量块（保留用户的 PATH、TEMP 等设置）
        if wtsapi32.WTSQueryUserToken(DWORD(session_id), ctypes.byref(user_token)):
            if not userenv.CreateEnvironmentBlock(ctypes.byref(env_block), user_token, False):
                log.warning("CreateEnvironmentBlock failed, err=%d", kernel32.GetLastError())
                env_block = LPVOID(0)
        elif require_user:
            log.warning("WTSQueryUserToken failed (session=%d), err=%d — 使用 SYSTEM 环境",
                        session_id, kernel32.GetLastError())
        else:
            log.info("无用户登录(登录屏)，secure agent 以裸 SYSTEM 环境运行 (session=%d)",
                     session_id)

        if env_block:
            # 将 Unicode 环境块解析为 dict，注入 CLASSROOM_WATCHDOG_PID，再重建块
            try:
                # 环境块是 wchar_t 序列: VAR=VAL\0VAR=VAL\0\0
                ptr = ctypes.cast(env_block, ctypes.POINTER(ctypes.c_wchar))
                raw_parts: list[str] = []
                offset = 0
                while True:
                    part = ctypes.wstring_at(ctypes.addressof(ptr.contents) + offset * 2)
                    if not part:
                        break
                    raw_parts.append(part)
                    offset += len(part) + 1  # +1 for null terminator

                # 注入 watchdog PID
                raw_parts.append(f"{ENV_WATCHDOG_PID}={env_pid}")

                # 重建环境块
                new_block_str = "\0".join(raw_parts) + "\0\0"
                new_block = ctypes.create_unicode_buffer(new_block_str, len(new_block_str))

                # 释放原始块
                userenv.DestroyEnvironmentBlock(env_block)
                env_block = LPVOID(0)  # 标记已释放，改用新块

                env_block_final = ctypes.cast(new_block, LPVOID)
            except Exception:
                log.exception("注入环境变量失败，使用原始环境块")
                env_block_final = env_block
        else:
            env_block_final = env_block

        # 5. 在用户会话中创建具有 SYSTEM 权限的进程
        si = STARTUPINFOW()
        si.cb = ctypes.sizeof(STARTUPINFOW)
        si.lpDesktop = desktop  # 用户桌面 winsta0\\default 或安全桌面 winsta0\\Winlogon
        pi = PROCESS_INFORMATION()

        creation_flags = CREATE_NO_WINDOW | HIGH_PRIORITY_CLASS
        if env_block_final:
            creation_flags |= CREATE_UNICODE_ENVIRONMENT

        if not advapi32.CreateProcessAsUserW(
            dup_token, None, cmd, None, None, False,
            creation_flags, env_block_final or None, cwd, ctypes.byref(si), ctypes.byref(pi),
        ):
            log.warning("CreateProcessAsUserW failed, err=%d", kernel32.GetLastError())
            return None

        pid = pi.dwProcessId
        kernel32.CloseHandle(pi.hProcess)
        kernel32.CloseHandle(pi.hThread)
        log.info("在用户会话 %d 中启动进程(管理员权限): PID=%d", session_id, pid)
        return pid

    except Exception:
        log.exception("_create_process_in_session 异常")
        return None
    finally:
        if system_token:
            kernel32.CloseHandle(system_token)
        if dup_token:
            kernel32.CloseHandle(dup_token)
        if user_token:
            kernel32.CloseHandle(user_token)
        if env_block:
            userenv.DestroyEnvironmentBlock(env_block)


def start_main_process() -> subprocess.Popen | int | None:
    """启动主客户端进程。

    如果 watchdog 运行在 Session 0（Windows 服务），则通过
    CreateProcessAsUser 在用户桌面会话中创建进程，保证 GUI 可用。
    否则直接用 subprocess 启动。
    """
    my_session = _get_current_session_id()
    user_session = _get_active_console_session()

    # Session 0（服务模式）→ 必须跨会话启动，不能在 Session 0 直接运行
    if my_session == 0 and user_session <= 0:
        log.info("Session 0 且无活跃用户会话，等待用户登录...")
        return None

    if my_session == 0 and user_session > 0:
        log.info("检测到 Session 0（服务模式），将在用户会话 %d 中启动主进程", user_session)
        cmd = f'"{PYTHON_EXE}" "{MAIN_SCRIPT}"'
        pid = _create_process_in_session(
            user_session, cmd, str(BASE_DIR), os.getpid(), ui_access=True,
        )
        if pid:
            log.info("主进程已在用户会话启动: PID=%d", pid)
            return pid
        else:
            # 用户可能尚未登录，不回退到 Session 0 直接启动（无桌面，客户端无法运行）
            log.warning("跨会话启动失败（用户可能尚未登录），等待用户登录后重试")
            return None

    # 常规启动（已在用户会话中）
    try:
        env = os.environ.copy()
        env[ENV_WATCHDOG_PID] = str(os.getpid())

        # 拉起新实例前，若上一轮输出已超阈值则做一次手动滚转（只能在 main 未持有文件时进行）
        _rotate_main_stdout_if_needed()

        CREATE_NO_WINDOW = 0x08000000
        HIGH_PRIORITY_CLASS = 0x00000080
        main_log_file = open(str(MAIN_STDOUT_LOG), "a", encoding="utf-8", errors="replace")
        proc = subprocess.Popen(
            [PYTHON_EXE, str(MAIN_SCRIPT)],
            cwd=str(BASE_DIR),
            env=env,
            creationflags=CREATE_NO_WINDOW | HIGH_PRIORITY_CLASS,
            stdout=main_log_file,
            stderr=main_log_file,
        )
        log.info("启动主进程: PID=%d，stdout/stderr 捕获到: %s", proc.pid, MAIN_STDOUT_LOG)
        return proc
    except Exception:
        log.exception("启动主进程失败")
        return None


# ============================================================================
# 安全桌面 agent (client.secure_agent)：已停用。
# start_secure_agent / should_respawn_agent 保留供将来清理。
# ============================================================================


def should_respawn_agent(pid, last_session: int, current_session: int) -> bool:
    """是否需要(重新)拉起 agent：进程不在 → 拉；控制台会话变了(注销→登录)→ 重拉。"""
    if not pid:
        return True
    if last_session != current_session:
        return True
    return False


def should_run_headless(user_logged_in: bool) -> bool:
    """无人登录时才跑 headless 客户端（登录屏看屏/遠控宿主）。"""
    return not user_logged_in


def should_respawn_headless(pid, last_session: int, current_session: int) -> bool:
    """是否需要(重新)拉起 headless：进程不在 → 拉；控制台会话变了 → 重拉。"""
    if not pid:
        return True
    if last_session != current_session:
        return True
    return False


def _is_user_logged_in(session_id) -> bool:
    """控制台会话是否有交互用户登录（WTSQueryUserToken 成功=有用户）。
    无人登录的登录屏返回 False；session_id 非法或探测失败也返回 False。"""
    if session_id is None or session_id < 0:
        return False
    try:
        token = ctypes.wintypes.HANDLE(0)
        if ctypes.windll.wtsapi32.WTSQueryUserToken(
            ctypes.wintypes.DWORD(session_id), ctypes.byref(token)
        ):
            ctypes.windll.kernel32.CloseHandle(token)
            return True
    except Exception:
        log.debug("WTSQueryUserToken 探测失败 (session=%s)", session_id, exc_info=True)
    return False


_MIGRATE_THROTTLE_SEC = 3.0  # spawn 节流:抑制 FUS 高频切换 / crash 循环(kill 不节流)


def _is_native_service_running_external() -> bool:
    """检查 classroom_service.exe 是否已在运行（通过网关管道或单实例互斥体）。"""
    if sys.platform != "win32":
        return False
    try:
        k32 = ctypes.windll.kernel32
        if k32.WaitNamedPipeW(GATEWAY_PIPE_NAME, 50):
            return True
        SYNCHRONIZE = 0x00100000
        for mname in ("Global\\ClassroomControl_NativeService_Mutex",
                      "Local\\ClassroomControl_NativeService_Mutex"):
            h = k32.OpenMutexW(SYNCHRONIZE, False, mname)
            if h:
                k32.CloseHandle(h)
                return True
    except Exception:
        pass
    return False


_AUTH_HINTS_PREFIX = "AUTH_HINTS_JSON:"


def _probe_native_service_auth_hints_inproc() -> dict:
    """在短生命周期子进程中读取设备配置并按社区版规则派生 comm_secret。"""
    comm_secret = ""
    device_id = ""
    config_error = ""
    base_str = str(BASE_DIR)
    if base_str not in sys.path:
        sys.path.insert(0, base_str)
    try:
        from client.config import load_config, get_device_id
        from community_wire import derive_community_comm_secret
        cfg = load_config()
        device_id = get_device_id() or ""
        secret_key = str(getattr(getattr(cfg, "server", None), "secret_key", "") or "")
        if secret_key:
            comm_secret = derive_community_comm_secret(secret_key)
    except Exception as exc:
        config_error = str(exc)
    return {
        "comm_secret": comm_secret,
        "device_id": device_id,
        "config_error": config_error,
    }


def _cli_print_auth_hints() -> int:
    payload = _probe_native_service_auth_hints_inproc()
    sys.stdout.write(f"{_AUTH_HINTS_PREFIX}{json.dumps(payload, ensure_ascii=False)}\n")
    sys.stdout.flush()
    return 0


def _load_native_service_auth_hints() -> tuple[str, str]:
    """通过短生命周期子进程加载 comm_secret 与 device_id 供 classroom_service.exe 使用（失败安全降级）。"""
    comm_secret = ""
    device_id = ""
    try:
        res = subprocess.run(
            [PYTHON_EXE, str(WATCHDOG_SCRIPT), "--print-auth-hints"],
            cwd=str(BASE_DIR),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception as exc:
        log.warning("子进程加载原生服务认证配置失败: %s", exc)
        log.info("原生服务认证预载完成: device_id=- has_comm_secret=False")
        return "", ""

    payload = None
    for line in reversed((res.stdout or "").splitlines()):
        if line.startswith(_AUTH_HINTS_PREFIX):
            raw = line[len(_AUTH_HINTS_PREFIX):]
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    payload = parsed
                    break
            except Exception:
                pass

    if payload is None:
        detail = (res.stderr or res.stdout or "").strip()[:160]
        log.warning("子进程加载原生服务认证配置无有效输出 (rc=%s): %s", res.returncode, detail)
        log.info("原生服务认证预载完成: device_id=- has_comm_secret=False")
        return "", ""

    comm_secret = str(payload.get("comm_secret") or "")
    device_id = str(payload.get("device_id") or "")
    config_error = str(payload.get("config_error") or "")

    if config_error:
        log.warning("加载原生服务认证配置失败: %s", config_error)

    log.info("原生服务认证预载完成: device_id=%s has_comm_secret=%s", device_id or "-", bool(comm_secret))
    return comm_secret, device_id


def ensure_native_service_process(proc: subprocess.Popen | None) -> tuple[subprocess.Popen | None, bool]:
    """在 Session 0 / 当前会话自动拉起并监管 classroom_service.exe 网关常驻进程。

    返回 (proc_handle, is_alive)。二进制不存在或显式禁用时返回 (None, False)，
    由 watchdog 回退至旧版 main_new.py --headless 路径。
    """
    if sys.platform != "win32":
        return None, False
    if os.environ.get("CLASSROOM_DISABLE_NATIVE_SERVICE", "").strip() == "1":
        return None, False
    if not NATIVE_SERVICE_EXE.is_file():
        return None, False

    if proc is not None and proc.poll() is None:
        return proc, True
    if _is_native_service_running_external():
        return None, True

    comm_secret, device_id = _load_native_service_auth_hints()
    cfg_path = BASE_DIR / "client_config.yaml"
    argv = [
        str(NATIVE_SERVICE_EXE),
        "--daemon",
        "--gateway",
        "--gateway-pipe", GATEWAY_PIPE_NAME,
    ]
    if cfg_path.is_file():
        argv.extend(["--config", str(cfg_path)])
    if device_id:
        argv.extend(["--device-id", device_id])

    env = os.environ.copy()
    if comm_secret:
        env["CLASSROOM_COMM_SECRET"] = comm_secret

    try:
        CREATE_NO_WINDOW = 0x08000000
        HIGH_PRIORITY_CLASS = 0x00000080
        new_proc = subprocess.Popen(
            argv,
            cwd=str(BASE_DIR),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW | HIGH_PRIORITY_CLASS,
        )
        log.info("Session 0 原生服务已自动启动: PID=%d (%s)", new_proc.pid, NATIVE_SERVICE_EXE.name)
        return new_proc, True
    except Exception as exc:
        log.warning("启动 classroom_service.exe 失败，回退旧版模式: %s", exc)
        return None, False


def _stop_native_service(proc: subprocess.Popen | None) -> None:
    """在更新暂停窗口或卸载时干净停止 classroom_service.exe 与 session_agent，释放文件句柄。"""
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
    if sys.platform == "win32":
        for img in ("classroom_service.exe", "classroom_session_agent.exe"):
            try:
                subprocess.run(
                    ["taskkill", "/F", "/IM", img],
                    capture_output=True, timeout=5,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except Exception:
                pass


def decide_supervisor_action(active_present, active_session, active_mode,
                             console_session, user_in, is_paused, now,
                             last_spawn, throttle_sec,
                             native_service_active: bool = False):
    """console-follower 纯决策函数(零副作用,OS 调用留在循环里)。

    不变条件:始终在 console 所在会话跑且只跑一个 desired-mode 客户端。
    当 native_service_active=True（C++ Session 0 常驻网关已就绪）且无人登录时，
    由 classroom_service.exe + classroom_session_agent.exe 持续接管登录屏，
    不再拉起高开销的 Python main_new.py --headless。
    返回 (action, mode):
      - ("noop", "")            : 已对齐 / 暂停 / 无 console / 节流冷却中
      - ("kill", active_mode)   : 受管客户端在错会话或错模式 → 杀(不受节流约束)
      - ("spawn", desired_mode) : 当前无受管客户端且过了节流 → 起 desired 模式
    """
    if is_paused:
        return ("noop", "")
    # 无 console(注销瞬间/全 0xFFFFFFFF→-1)或 Session 0(无交互桌面)→ 不动
    if console_session is None or console_session <= 0:
        return ("noop", "")
    if native_service_active and not user_in:
        if active_present:
            return ("kill", active_mode)
        return ("noop", "")
    desired = "user" if user_in else "headless"
    if active_present and (active_session != console_session or active_mode != desired):
        return ("kill", active_mode)
    if not active_present and (now - last_spawn) >= throttle_sec:
        return ("spawn", desired)
    return ("noop", "")


def _terminate_pid(pid: int) -> None:
    """best-effort 结束一个进程(会话切换时清理旧 agent)。"""
    if not pid or pid <= 0:
        return
    try:
        subprocess.run(["taskkill", "/F", "/PID", str(pid)],
                       capture_output=True, timeout=5)
    except Exception as exc:
        log.debug("terminate pid %d failed: %s", pid, exc)


# ── 进程级活性检测(冻结自愈)────────────────────────────────────────────────
# 2026-07-14 事故:客户端进程整体冻结(跨线程 Tk/GIL 死锁一类,所有 Python 线程
# 停摆,含 main_new 的 GUI 假死哨兵自身),进程存活判定看不出异常,设备在服务端
# 离线直到人工重启。对策:客户端心跳线程(client/liveness.py)每 15s 原子写
# {"pid","ts"} 到 LIVENESS_HB_FILE;这里 LivenessMonitor 观察文件 mtime,
# pid 匹配且停滞 >LIVENESS_STALE_S、再经 LIVENESS_CONFIRM_GAP_S 复查仍未前进
# (双确认防睡眠唤醒误杀)→ 先 MiniDumpWriteDump 转储取证,再强杀由 respawn 重启。
# 未带心跳线程的旧版客户端没有匹配 pid 的心跳文件 → 永远 "wait",天然被动兼容。
LIVENESS_HB_FILE = LOG_DIR / "client_alive.hb"
LIVENESS_STALE_S = 180.0
LIVENESS_CONFIRM_GAP_S = 60.0
LIVENESS_POLL_S = 10.0        # 心跳文件读取节流(主循环 1s 一圈,判定时标是分钟级)
LIVENESS_FUTURE_TOL_S = 60.0  # mtime 允许略超前 now 的容差;远未来 = 时钟回拨,按停滞跟踪
FROZEN_DUMP_KEEP = 3


def read_heartbeat(path) -> "tuple[int, float] | None":
    """读心跳文件 → (pid, mtime);缺失/损坏返回 None,绝不抛。"""
    try:
        import json
        p = Path(path)
        mtime = p.stat().st_mtime
        data = json.loads(p.read_text(encoding="utf-8"))
        pid = data.get("pid")
        if not isinstance(pid, int):
            return None
        return (pid, mtime)
    except Exception:
        return None


class LivenessMonitor:
    """冻结判定纯逻辑(时间显式注入,零 OS 依赖,便于单测)。

    observe() 返回:
      "ok"   — 心跳新鲜,一切正常
      "wait" — 无心跳/pid 不匹配/停滞未过双确认 → 不动手
      "kill" — pid 匹配且 mtime 停滞超限、复查 confirm_gap 后仍未前进 → 确认冻结
    """

    def __init__(self, stale_limit: float = LIVENESS_STALE_S,
                 confirm_gap: float = LIVENESS_CONFIRM_GAP_S):
        self._stale_limit = float(stale_limit)
        self._confirm_gap = float(confirm_gap)
        self.reset()

    def reset(self) -> None:
        """清空停滞跟踪(受管进程更替/守护暂停/处置完毕后调用)。"""
        self._stale_pid = 0
        self._stale_mtime = 0.0
        self._stale_since = 0.0

    def observe(self, hb: "tuple[int, float] | None", active_pid: int, now: float) -> str:
        if not hb or not active_pid or active_pid <= 0:
            return "wait"
        pid, mtime = hb
        if pid != active_pid:
            return "wait"
        # 新鲜窗口允许 mtime 略超前(时钟微漂);远未来 mtime = 系统时钟被大幅回拨,
        # 不能按"未过期"放行(冻结进程会漏检到时钟追平),交给下面的停滞跟踪:
        # 健康客户端 mtime 持续前进 → 不断重置;冻结 → mtime 停住 → 双确认判死。
        age = now - mtime
        if -LIVENESS_FUTURE_TOL_S <= age <= self._stale_limit:
            self.reset()
            return "ok"
        # 停滞:双确认——同一 pid、同一 mtime 持续 confirm_gap 才判死。
        # mtime 前进(睡眠唤醒后心跳线程恢复写入)→ 重新起算。
        if self._stale_pid != pid or self._stale_mtime != mtime:
            self._stale_pid = pid
            self._stale_mtime = mtime
            self._stale_since = now
            return "wait"
        if now - self._stale_since >= self._confirm_gap:
            return "kill"
        return "wait"


def _rotate_frozen_dumps(out_dir: Path, keep: int = FROZEN_DUMP_KEEP) -> None:
    """只保留最新 keep 个 frozen_client_*.dmp,其余删除。"""
    try:
        dumps = sorted(Path(out_dir).glob("frozen_client_*.dmp"),
                       key=lambda p: p.stat().st_mtime, reverse=True)
        for p in dumps[keep:]:
            try:
                p.unlink()
            except Exception:
                pass
    except Exception as exc:
        log.debug("rotate frozen dumps failed: %s", exc)


def _pid_is_client_process(pid: int) -> bool:
    """强杀前的身份校验:PID 必须是 python 启动的 main_new.py。

    心跳文件里的 pid 可能早已死亡并被 Windows 复用给无关进程(文件残留场景),
    watchdog 以 SYSTEM 跑,taskkill /F 杀错人不可接受 → 查不出身份一律不杀。
    匹配规则与 _terminate_main_processes 的卸载路径一致(python + main_new.py)。
    """
    if not pid or pid <= 0:
        return False
    try:
        res = subprocess.run(
            ["wmic", "process", "where", f"ProcessId={int(pid)}",
             "get", "ProcessId,CommandLine", "/format:csv"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        for line in (res.stdout or "").splitlines():
            parts = line.strip().split(",")
            if len(parts) < 2 or parts[-1].strip() != str(int(pid)):
                continue
            low = line.lower()
            if "main_new.py" in low and "python" in low:
                return True
        return False
    except Exception as exc:
        log.warning("身份校验失败(宁可不杀) pid=%d: %s", pid, exc)
        return False


def _kill_frozen_client(pid: int, reason: str, hb_file=None) -> None:
    """确认冻结后的处置:转储取证(独立线程限时,防 dump 自身卡死)→ 强杀 → 删心跳文件。

    删文件是硬要求:残留的死 pid 心跳若不清掉,会成为后续误判的常备素材
    (尤其新客户端是不带心跳线程的旧版本时)。
    """
    log.critical("活性哨兵:客户端进程冻结(%s, pid=%d)——转储取证后强杀,交由 respawn 重启",
                 reason, pid)
    _dump_result: list = []
    _t = threading.Thread(
        target=lambda: _dump_result.append(write_frozen_minidump(pid)),
        name="frozen-dump", daemon=True)
    _t.start()
    _t.join(timeout=30)
    if _dump_result and _dump_result[0]:
        log.critical("活性哨兵:已转储冻结现场 %s(windbg/py-spy 可定位卡死点)", _dump_result[0])
    else:
        log.warning("活性哨兵:minidump 转储失败或超时,直接强杀")
    _terminate_pid(pid)
    try:
        Path(hb_file if hb_file is not None else LIVENESS_HB_FILE).unlink(missing_ok=True)
    except Exception as exc:
        log.warning("活性哨兵:清理心跳文件失败: %s", exc)


def _handle_freeze_verdict(pid: int, reason: str, hb_file=None) -> bool:
    """LivenessMonitor 判死后的统一出口:身份校验 → 杀 或 拆弹。

    判死只说明「心跳文件的 mtime 停滞」,不说明 pid 还指向客户端进程——文件可能是
    上一个客户端死后残留的,pid 已被 Windows 复用给无关进程(watchdog 以 SYSTEM 跑,
    taskkill /F 杀错人不可接受)。所以:
    - 校验通过(确是 python + main_new.py)→ 转储+强杀,返回 True;
    - 校验不通过 → 绝不杀,删掉残留心跳文件拆弹(否则死 pid 永远是常备杀单),
      返回 False。两处判死调用点(受管检测 / spawn-skip 无主持锁者)都必须走这里。
    """
    hb_path = Path(hb_file if hb_file is not None else LIVENESS_HB_FILE)
    if _pid_is_client_process(pid):
        _kill_frozen_client(pid, reason, hb_file=hb_path)
        return True
    log.warning("活性哨兵:pid=%d 心跳停滞但身份校验不是客户端进程(死 pid 残留/已被复用),"
                "不杀,删除残留心跳文件拆弹 (%s)", pid, reason)
    try:
        hb_path.unlink(missing_ok=True)
    except Exception as exc:
        log.warning("活性哨兵:删除残留心跳文件失败: %s", exc)
    return False


def _remove_heartbeat_if_pid(pid: int, hb_file=None) -> None:
    """客户端按预期消亡(自然退出/迁移杀)后清掉它写的心跳文件。

    残留的死 pid 心跳是后续误报的常备素材(spawn-skip 分支会反复对它双确认)。
    只在 hb 里的 pid 与消亡者一致时才删——心跳文件 user/headless 两模式共用,
    另一模式的活客户端可能正在写。
    """
    hb_path = Path(hb_file if hb_file is not None else LIVENESS_HB_FILE)
    try:
        hb = read_heartbeat(hb_path)
        if hb and hb[0] == pid:
            hb_path.unlink(missing_ok=True)
    except Exception as exc:
        log.debug("清理消亡客户端心跳文件失败 (pid=%d): %s", pid, exc)


def write_frozen_minidump(pid: int, out_dir: "Path | None" = None) -> "Path | None":
    """对冻结进程写 MiniDump(MiniDumpNormal:全线程栈+模块表,体积小)。

    在杀进程前调用,留下现场供 windbg/py-spy 定位卡死点(native 栈可直接看到
    卡在 Tcl 锁 / GIL 还是别处)。best-effort:任何失败返回 None,不阻塞处置。
    """
    if sys.platform != "win32" or not pid or pid <= 0:
        return None
    h_proc = None
    try:
        out = Path(out_dir) if out_dir is not None else LOG_DIR
        out.mkdir(parents=True, exist_ok=True)
        dump_path = out / time.strftime(f"frozen_client_%Y%m%d-%H%M%S_{pid}.dmp")
        PROCESS_QUERY_INFORMATION = 0x0400
        PROCESS_VM_READ = 0x0010
        PROCESS_DUP_HANDLE = 0x0040
        h_proc = ctypes.windll.kernel32.OpenProcess(
            PROCESS_QUERY_INFORMATION | PROCESS_VM_READ | PROCESS_DUP_HANDLE,
            False, int(pid))
        if not h_proc:
            return None
        import msvcrt
        # 先写 .part 成功后再改名:写一半被中断(dump 线程被放弃/进程被杀)的
        # 半截文件不会混进 *.dmp 轮转挤掉完好的旧转储
        part_path = dump_path.with_suffix(".dmp.part")
        with open(part_path, "wb") as f:
            ok = ctypes.windll.dbghelp.MiniDumpWriteDump(
                h_proc, int(pid), msvcrt.get_osfhandle(f.fileno()),
                0,  # MiniDumpNormal
                None, None, None)
        if not ok:
            try:
                part_path.unlink()
            except Exception:
                pass
            return None
        os.replace(part_path, dump_path)
        _rotate_frozen_dumps(out)
        return dump_path
    except Exception as exc:
        log.warning("write_frozen_minidump failed (pid=%d): %s", pid, exc)
        return None
    finally:
        if h_proc:
            try:
                ctypes.windll.kernel32.CloseHandle(h_proc)
            except Exception:
                pass


def start_secure_agent() -> int | None:
    """在当前控制台会话的 Winlogon 安全桌面启动 secure_agent。

    与 main 不同：目标桌面是 winsta0\\Winlogon，且容忍无用户登录(登录屏)。
    返回新进程 PID，失败返回 None。
    """
    session = _get_active_console_session()
    if session is None or session < 0:
        log.info("secure agent: 暂无活跃控制台会话，等待")
        return None
    # 按脚本路径启动（与 main 一致）：内嵌版 Python 不把 cwd 加进 sys.path，
    # 故 `-m` 会 "No module named" 秒退；__main__.py 自己会把 BASE_DIR 注入
    # sys.path 以解析 `from client.secure_agent import ...`。
    agent_script = BASE_DIR / "client" / "secure_agent" / "__main__.py"
    if not agent_script.exists():
        log.error("secure agent 脚本不存在: %s（BASE_DIR=%s）— 不启动", agent_script, BASE_DIR)
        return None
    cmd = f'"{PYTHON_EXE}" "{agent_script}"'
    log.info("secure agent 启动命令: %s", cmd)
    # 进程常驻普通桌面 winsta0\default（直接拉到 winsta0\Winlogon 会被系统在初始化
    # 阶段秒杀）。后续要在安全桌面渲染/截屏时，由 agent 内部用 SetThreadDesktop 把
    # 单独线程切到 Winlogon 桌面去做，而非让整个进程住在安全桌面。
    pid = _create_process_in_session(
        session, cmd, str(BASE_DIR), os.getpid(),
        desktop="winsta0\\default", require_user=False,
    )
    if pid:
        log.info("secure agent 已启动: PID=%d session=%d (winsta0\\default)", pid, session)
    else:
        log.error("secure agent 启动失败 (session=%d) — 见上方 CreateProcessAsUserW 错误码", session)
    return pid


def start_headless_process() -> int | None:
    """无人登录时在控制台会话启动 headless 客户端（登录屏看屏/遠控宿主）。

    与 start_main_process 不同：容忍无用户登录（require_user=False），常驻普通桌面
    winsta0\\default（进程不挂 Winlogon，抓屏由 secure_capture 用 SetThreadDesktop 完成）。
    返回新进程 PID，失败返回 None。
    """
    session = _get_active_console_session()
    if session is None or session < 0:
        log.info("headless: 暂无活跃控制台会话，等待")
        return None
    cmd = f'"{PYTHON_EXE}" "{MAIN_SCRIPT}" --headless'
    log.info("headless 启动命令: %s", cmd)
    pid = _create_process_in_session(
        session, cmd, str(BASE_DIR), os.getpid(),
        desktop="winsta0\\default", require_user=False,
    )
    if pid:
        log.info("headless 客户端已启动: PID=%d session=%d", pid, session)
    else:
        log.error("headless 客户端启动失败 (session=%d) — 见上方 CreateProcessAsUserW 错误码", session)
    return pid


def ensure_watchdog_running() -> str:
    """供主进程(持 SYSTEM token)周期调用：watchdog 不在则优先 sc start 服务，
    服务不存在则兜底 spawn 一个裸 watchdog 进程。返回状态字符串便于日志/测试。

    专门补「管理员 sc stop 干净停服」缺口——服务被干净停止后不会自启，
    而 main 仍存活且有权限拉回。尊重 PAUSE_FLAG，避免与更新器抢。
    """
    if is_paused():
        return "paused"
    if _is_watchdog_mutex_held():
        return "alive"
    # watchdog 不在：优先重启 Windows 服务（最稳，受 SCM 监管）。
    try:
        res = subprocess.run(
            ["sc", "start", SERVICE_NAME],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode == 0:
            log.info("ensure_watchdog_running: 已 sc start 服务")
            return "started_service"
    except Exception as exc:
        log.warning("ensure_watchdog_running: sc start 异常: %s", exc)
    # 服务不存在/启动失败 → 兜底拉一个裸 watchdog 进程。
    try:
        start_watchdog_from_main()
        log.info("ensure_watchdog_running: 服务不可用，已兜底 spawn 裸 watchdog")
        return "spawned_fallback"
    except Exception:
        log.exception("ensure_watchdog_running: 兜底 spawn 失败")
        return "spawn_failed"


def apply_process_protection():
    """对自身进程应用 DACL 保护"""
    try:
        from client.process_protect import protect_current_process, hide_from_tasklist
        if protect_current_process():
            log.info("守护进程 DACL 保护已启用")
        hide_from_tasklist()
    except Exception:
        log.exception("应用进程保护失败")


def _try_send_sas() -> bool:
    """调用 sas.dll 的 SendSAS 触发 Ctrl+Alt+Del 安全屏。

    需要进程为 LocalSystem 且已启用 SoftwareSASGeneration 策略(install_service 会设)。
    """
    try:
        sas = ctypes.windll.LoadLibrary("sas.dll")
        # void SendSAS(BOOL AsUser); FALSE = 以服务/系统身份发出
        sas.SendSAS(False)
        log.info("SendSAS 已执行 (Ctrl+Alt+Del)")
        return True
    except Exception as exc:
        log.warning("SendSAS 失败 (需 LocalSystem + SoftwareSASGeneration 策略): %s", exc)
        return False


def _sas_watch_loop() -> None:
    """轮询 SAS 请求标志文件 → 代发 Ctrl+Alt+Del。延迟约 0.3s。"""
    while True:
        try:
            if SAS_REQUEST_FLAG.exists():
                try:
                    SAS_REQUEST_FLAG.unlink()
                except Exception:
                    pass
                ok = _try_send_sas()
                try:
                    import json
                    SAS_DONE_FLAG.write_text(
                        json.dumps({"ok": ok, "ts": time.time()}), encoding="utf-8"
                    )
                except Exception:
                    pass
        except Exception:
            pass
        time.sleep(0.3)


def is_paused() -> bool:
    """检查是否处于暂停状态（更新期间）"""
    try:
        if not PAUSE_FLAG.exists():
            return False
        # 检查标志文件是否过期
        age = time.time() - PAUSE_FLAG.stat().st_mtime
        if age > PAUSE_MAX_SEC:
            log.warning("暂停标志已过期 (%.0f秒)，自动恢复守护", age)
            resume_watchdog()
            return False
        return True
    except Exception:
        return False


def pause_watchdog():
    """暂停守护（由 updater 在更新前调用）"""
    try:
        PAUSE_FLAG.parent.mkdir(parents=True, exist_ok=True)
        PAUSE_FLAG.write_text(str(time.time()), encoding="utf-8")
        log.info("守护已暂停（更新模式）")
    except Exception:
        log.exception("写入暂停标志失败")


def resume_watchdog():
    """恢复守护（由 updater_apply 在更新完成后调用）"""
    try:
        if PAUSE_FLAG.exists():
            PAUSE_FLAG.unlink()
            log.info("守护已恢复")
    except Exception:
        log.exception("删除暂停标志失败")


def _cleanup_stale_files():
    """启动时清理上次运行遗留的临时/标志文件，防止残留状态影响正常启动。"""
    # 1. 清除暂停标志（更新中断后可能残留）
    resume_watchdog()

    # 清除遗留的 SAS 请求/完成标志，避免启动时误触发一次 Ctrl+Alt+Del
    for f in (SAS_REQUEST_FLAG, SAS_DONE_FLAG):
        try:
            if f.exists():
                f.unlink()
        except Exception:
            pass

    # 2. 清除 updater 残留的 applying 状态（更新中断后可能卡在 applying）
    #    但如果 last_result.json 已经记录了成功结果，说明更新实际完成了，
    #    只是 state.json 还没来得及被主进程刷新 —— 此时应标记为 idle 而非 error。
    updater_dir = LOG_DIR / "updater"
    updater_state = updater_dir / "state.json"
    try:
        if updater_state.exists():
            import json
            data = json.loads(updater_state.read_text(encoding="utf-8") or "{}")
            if isinstance(data, dict) and data.get("state") == "applying":
                # 检查 last_result.json 是否已有成功结果
                result_path = updater_dir / "last_result.json"
                update_succeeded = False
                if result_path.exists():
                    try:
                        result = json.loads(result_path.read_text(encoding="utf-8") or "{}")
                        if isinstance(result, dict) and result.get("ok") and result.get("finished_at"):
                            update_succeeded = True
                    except Exception:
                        pass

                if update_succeeded:
                    data["state"] = "idle"
                    data["last_error"] = ""
                    data["prepared_release_id"] = 0
                    data["prepared_version"] = ""
                    data["prepared_path"] = ""
                    data["prepared_sha256"] = ""
                    data["prepared_size"] = 0
                    data["prepared_at"] = ""
                    data["prepared_manifest"] = None
                    updater_state.write_text(
                        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
                    )
                    log.info("重置 updater 状态: applying → idle（last_result 显示更新已成功）")
                else:
                    data["state"] = "error"
                    data["last_error"] = "watchdog: update interrupted by restart"
                    updater_state.write_text(
                        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
                    )
                    log.info("重置 updater 状态: applying → error（更新被中断）")
    except Exception:
        log.exception("清理 updater 状态失败")


def run_watchdog():
    """守护进程主循环"""
    # 单实例保护：避免 reverse-bootstrap 协议在 ENV_WATCHDOG_PID 漏传时（例如
    # WTSQueryUserToken 失败、CreateEnvironmentBlock 失败 → env_block 回退为
    # NULL → 跨会话拉起的 main 拿不到 watchdog PID → 又起一个 watchdog）
    # 导致两个 watchdog 并发抢拉 main。
    # 互斥体在进程退出时自动释放，即使前一个 watchdog 被强杀也能正常接管。
    _watchdog_mutex_name = WATCHDOG_MUTEX_NAME
    _watchdog_mutex_handle = ctypes.windll.kernel32.CreateMutexW(
        None, False, _watchdog_mutex_name,
    )
    if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        try:
            sys.stderr.write(
                f"[watchdog] 已有守护进程在运行，本实例退出 (PID={os.getpid()})\n"
            )
            sys.stderr.flush()
        except Exception:
            pass
        ctypes.windll.kernel32.CloseHandle(_watchdog_mutex_handle)
        sys.exit(0)
    # 句柄留在本函数局部作用域，直到进程退出由 OS 自动释放——无需手动管理。
    # 保留为局部引用，避免被 GC 误回收。
    _ = _watchdog_mutex_handle  # noqa: F841

    # 把自己的 PID 写进进程环境块。后续 _create_process_in_session 若走到
    # env_block 为 NULL 的回退分支，CreateProcessAsUserW 会继承调用方 env，
    # 这样子进程仍能拿到 CLASSROOM_WATCHDOG_PID，不会再去反向拉新 watchdog。
    os.environ[ENV_WATCHDOG_PID] = str(os.getpid())

    _setup_watchdog_logging()
    log.info("守护进程启动: PID=%d", os.getpid())
    apply_process_protection()

    # 启动时清理上次运行遗留的临时/标志文件
    _cleanup_stale_files()

    # 远程桌面 Ctrl+Alt+Del 代发线程(LocalSystem 才能发 SAS)
    try:
        threading.Thread(target=_sas_watch_loop, name="sas-watch", daemon=True).start()
        log.info("SAS 代发线程已启动")
    except Exception as exc:
        log.warning("启动 SAS 代发线程失败: %s", exc)

    # ── console-follower 监管状态(统合 headless + main 两块)──
    # 不变条件:始终在 console 所在会话跑且只跑一个 desired-mode 客户端。
    # session/mode 不一致 → 杀旧(kill)→ 下轮起新(spawn);业务状态(锁屏等)由服务端
    # 重连后 auto_sync 重放,watchdog 不碰业务。
    active_proc: subprocess.Popen | None = None   # 同会话 subprocess(dev/非服务模式)
    active_pid: int = 0                            # 跨会话 spawn / 养子:只有 PID
    active_session: int = -1                       # 受管客户端所在会话
    active_mode: str = ""                          # "user" | "headless" | ""(无)
    native_service_proc: subprocess.Popen | None = None
    last_spawn: float = 0.0
    restart_times: list[float] = []
    _liveness = LivenessMonitor()                  # 进程级冻结检测(心跳文件停滞)
    _lv_next_poll = 0.0                            # 心跳文件读取节流(LIVENESS_POLL_S)

    # 逆向起动(start_client.bat)的 main 养子接管:ENV_MAIN_PID 已有运行中的主进程,
    # 直接接管,不重复启动(否则新实例会因互斥锁冲突 sys.exit(0))。
    _existing_pid_str = os.environ.get(ENV_MAIN_PID, "")
    if _existing_pid_str:
        try:
            _existing_pid = int(_existing_pid_str)
            if is_process_alive(_existing_pid):
                active_pid = _existing_pid
                active_mode = "user"
                active_session = _pid_session(_existing_pid)
                log.info("接管已在运行的主进程监控: PID=%d session=%d,跳过初始启动",
                         active_pid, active_session)
        except (ValueError, TypeError):
            pass

    while True:
        # 暂停模式:更新期间不杀不起(停滞跟踪一并清零,防解除暂停瞬间误判)，并释放原生 exe 锁
        if is_paused():
            _liveness.reset()
            if native_service_proc is not None or _is_native_service_running_external():
                log.info("守护暂停中，停止 classroom_service.exe 以便更新替换二进制...")
                _stop_native_service(native_service_proc)
                native_service_proc = None
            log.debug("守护暂停中,等待更新完成...")
            time.sleep(CHECK_INTERVAL)
            continue

        # ── Session 0 原生 C++ 常驻服务监管（看屏/远控/WS 永不断连）──
        native_service_proc, _native_svc_alive = ensure_native_service_process(native_service_proc)

        # ── 受管客户端生存判定(按模式非对称)──
        # user 模式:mutex 比 is_process_alive 可靠(跨会话句柄释放延迟 / PID 复用 /
        #            外部 start_client.bat 起的 main / 养子);若是同会话 Popen 用 poll。
        # headless 模式:只由 watchdog 起,PID 恒已知,is_process_alive 即可。
        if active_mode == "user":
            if active_proc is not None:
                _present = active_proc.poll() is None
            else:
                _pid_alive = is_process_alive(active_pid)
                _present = _is_main_mutex_held() or _pid_alive
                # 盲区修复:受管 pid 已死但 mutex 仍被持有 = 外部(start_client.bat)
                # 起的新 main 接了锁。此时受管冻结检测因 pid 对不上心跳永远 wait,
                # spawn-skip 检测又因 present 到不了 → 新客户端冻结将无人发现。
                # 把心跳文件里的活 pid 收编,哨兵改盯真正的持锁者。
                # 读文件与冻结检测共用 LIVENESS_POLL_S 节流(只读不占用槽位):
                # hb pid 也已死(残留文件)时此态可能长期持续,不能每秒 stat+read。
                if _present and active_pid and not _pid_alive and time.time() >= _lv_next_poll:
                    _hb_adopt = read_heartbeat(LIVENESS_HB_FILE)
                    if _hb_adopt and _hb_adopt[0] != active_pid and is_process_alive(_hb_adopt[0]):
                        log.info("受管 pid=%d 已死但 user mutex 仍被持有,收编心跳 pid=%d 继续监控",
                                 active_pid, _hb_adopt[0])
                        active_pid = _hb_adopt[0]
                        active_session = _pid_session(active_pid)
                        _liveness.reset()
        elif active_mode == "headless":
            _present = is_process_alive(active_pid)
        else:
            _present = False
        if not _present and active_mode:
            log.warning("受管客户端已退出 (mode=%s pid=%d),清理状态", active_mode, active_pid)
            _liveness.reset()                        # 停滞跟踪随受管对象一起清,防跨对象串台
            _remove_heartbeat_if_pid(active_pid)     # 死 pid 心跳残留 = 后续误报素材
            active_proc = None
            active_pid = 0
            active_session = -1
            active_mode = ""

        # ── 进程级冻结检测:活着 ≠ 健康(2026-07-14 事故,见 LivenessMonitor)──
        # 读文件按 LIVENESS_POLL_S 节流:判定时标是分钟级,不必每秒 stat+read。
        if _present and active_mode and active_pid:
            _lv_now = time.time()
            if _lv_now >= _lv_next_poll:
                _lv_next_poll = _lv_now + LIVENESS_POLL_S
                if _liveness.observe(read_heartbeat(LIVENESS_HB_FILE), active_pid, _lv_now) == "kill":
                    # 杀与不杀由 _handle_freeze_verdict 身份校验把关(pid 已被复用给
                    # 无关进程 → 只拆弹不杀)。两种结果下该 pid 都不再是可用客户端,
                    # 一律清状态交 respawn。
                    _handle_freeze_verdict(active_pid, f"mode={active_mode} 心跳停滞>{LIVENESS_STALE_S:.0f}s")
                    _liveness.reset()
                    active_proc = None
                    active_pid = 0
                    active_session = -1
                    active_mode = ""
                    time.sleep(CHECK_INTERVAL)
                    continue  # 下一轮 decide 得到 spawn

        # ── 决策(纯函数)──
        _console = _get_active_console_session()
        _user_in = _is_user_logged_in(_console)
        _action, _mode = decide_supervisor_action(
            bool(active_mode), active_session, active_mode,
            _console, _user_in, False, time.time(), last_spawn,
            _MIGRATE_THROTTLE_SEC,
            native_service_active=_native_svc_alive,
        )

        # ── 迁移:杀掉错会话/错模式的客户端 ──
        if _action == "kill":
            log.info("迁移:杀客户端 (mode=%s pid=%d session=%d → console=%d user_in=%s)",
                     active_mode, active_pid, active_session, _console, _user_in)
            _terminate_pid(active_pid)
            if active_proc is not None:
                try:
                    active_proc.wait(timeout=3)
                except Exception:
                    pass
            else:
                # 等 mutex 释放(mode-aware)最多 3s,确保新客户端取 mutex 不与垂死旧客户端竞争
                _deadline = time.time() + 3.0
                while time.time() < _deadline:
                    if active_mode == "user" and not _is_main_mutex_held():
                        break
                    if active_mode == "headless" and not _is_headless_mutex_held():
                        break
                    time.sleep(0.2)
            # 停滞跟踪必须随迁移杀清零:否则带着旧对象的 _stale_since,下一轮
            # spawn-skip 分支读到同 pid 心跳会跳过 60s 双确认窗口直接判死。
            _liveness.reset()
            _remove_heartbeat_if_pid(active_pid)
            active_proc = None
            active_pid = 0
            active_session = -1
            active_mode = ""
            time.sleep(CHECK_INTERVAL)
            continue  # 下一轮 decide 会得到 ("spawn", desired)

        # ── spawn:经全套安全门起 desired 模式客户端 ──
        if _action == "spawn":
            # 1) 对应模式 mutex 已持有 = 已有该模式客户端在跑 → 跳过(不计入限频)。
            #    无主持锁客户端(watchdog 重启后未接管)冻结时会永远占着 mutex 堵死
            #    respawn → 借心跳文件里的 pid 做同样的冻结检测,确认后转储+强杀。
            if (_mode == "user" and _is_main_mutex_held()) or \
                    (_mode == "headless" and _is_headless_mutex_held()):
                _lv_now = time.time()
                if _lv_now >= _lv_next_poll:
                    _lv_next_poll = _lv_now + LIVENESS_POLL_S
                    _hb = read_heartbeat(LIVENESS_HB_FILE)
                    # observe 借 _hb[0] 自证 pid 匹配,只用于驱动停滞双确认状态机;
                    # 杀与不杀由 _handle_freeze_verdict 的身份校验最终把关——残留
                    # 心跳里的死 pid(可能已被复用给无关进程)只拆弹不杀。
                    if _hb and _liveness.observe(_hb, _hb[0], _lv_now) == "kill":
                        _handle_freeze_verdict(_hb[0], f"unmanaged {_mode} mutex-holder 心跳停滞")
                        _liveness.reset()
                log.debug("%s mutex 被持有,已有客户端在跑,跳过本轮 spawn", _mode)
                time.sleep(CHECK_INTERVAL)
                continue

            # 2) 急速重启限频
            _now = time.time()
            restart_times = [t for t in restart_times if _now - t < RAPID_RESTART_WINDOW]
            if len(restart_times) >= MAX_RAPID_RESTARTS:
                log.warning("重启过于频繁,冷却 30 秒...")
                time.sleep(30)
                restart_times.clear()
            time.sleep(RESTART_COOLDOWN)

            # 4) sleep 期间状态可能变:再确认 pause / 对应模式 mutex
            if is_paused():
                log.info("RESTART_COOLDOWN 期间检测到 pause_flag,本轮跳过 spawn")
                continue
            if _mode == "user" and _is_main_mutex_held():
                log.info("RESTART_COOLDOWN 期间 user mutex 已被持有,本轮跳过 spawn")
                continue
            if _mode == "headless" and _is_headless_mutex_held():
                log.info("RESTART_COOLDOWN 期间 headless mutex 已被持有,本轮跳过 spawn")
                continue

            # 5) self-heal:拉起前核对文件齐全,缺失从 pristine 恢复
            try:
                from client import self_heal
                _heal = self_heal.verify_and_repair(BASE_DIR)
                if _heal.get("missing"):
                    log.warning("self-heal: missing=%d restored=%d unrecoverable=%d",
                                _heal.get("missing"), _heal.get("restored"),
                                len(_heal.get("unrecoverable") or []))
            except Exception as _heal_exc:
                log.warning("self-heal 调用失败(继续拉起客户端): %s", _heal_exc)

            # 6) spawn(先记 last_spawn,失败也节流 3s 再试,避免硬刷)
            last_spawn = time.time()
            _target_session = _get_active_console_session()
            if _mode == "user":
                _result = start_main_process()
                if isinstance(_result, subprocess.Popen):
                    active_proc = _result
                    active_pid = _result.pid
                    active_session = _target_session
                    active_mode = "user"
                    restart_times.append(time.time())
                elif isinstance(_result, int) and _result > 0:
                    active_pid = _result
                    active_session = _target_session
                    active_mode = "user"
                    restart_times.append(time.time())
            else:  # headless
                _result = start_headless_process()
                if isinstance(_result, int) and _result > 0:
                    active_pid = _result
                    active_session = _target_session
                    active_mode = "headless"
                    restart_times.append(time.time())

        time.sleep(CHECK_INTERVAL)


def start_watchdog_from_main():
    """
    由 main_new.py 调用：如果守护进程未运行，则启动它。
    如果守护进程已在运行，则仅更新 PID 信息。
    """
    watchdog_pid_str = os.environ.get(ENV_WATCHDOG_PID, "")
    if watchdog_pid_str:
        try:
            wpid = int(watchdog_pid_str)
            if is_process_alive(wpid):
                return wpid  # 守护进程已在运行
        except (ValueError, TypeError):
            pass

    # 启动守护进程
    try:
        env = os.environ.copy()
        env[ENV_MAIN_PID] = str(os.getpid())

        CREATE_NO_WINDOW = 0x08000000
        proc = subprocess.Popen(
            [PYTHON_EXE, str(WATCHDOG_SCRIPT)],
            cwd=str(BASE_DIR),
            env=env,
            creationflags=CREATE_NO_WINDOW,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        log.info("从主进程拉起守护进程: PID=%d", proc.pid)
        return proc.pid
    except Exception:
        log.exception("从主进程启动守护进程失败")
        return None


# --- Windows 服务支持（通过 nssm） ---

NSSM_EXE = BASE_DIR / "tools" / "nssm.exe"
SERVICE_NAME = "ClassroomControlClient"
SERVICE_DISPLAY_NAME = "课堂管控系统 - 学生客户端"
SERVICE_DESCRIPTION = "课堂管控系统学生端守护服务，负责维持客户端运行和网络管控。"

GUARDIAN_SCRIPT = BASE_DIR / "guardian_task.py"
TASK_PERIODIC = "ClassroomControlGuardian"
TASK_LOGON = "ClassroomControlGuardianLogon"
RUN_KEY_PATH = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Run"
RUN_KEY_NAME = "ClassroomControlGuardian"

# 服务安全描述符：拒绝管理员(BA)/认证用户(AU) 停止(WP)+删除(SD)。deny ACE 必须排在
# allow 之前才生效。
# 注意：LocalSystem 的令牌本身属于 Administrators 组，故该 deny 同样会拦住 SYSTEM 的
# stop/delete——因此任何 stop/delete（包括卸载/维护）都必须先调用 unlock_service() 把 SD
# 还原为默认。deny 只禁 WP+SD，未禁 WRITE_DAC(WD)，所以提权管理员仍可 sc sdset 解锁后再停。
SERVICE_SDDL_HARDENED = (
    "D:"
    "(D;;WPSD;;;BA)(D;;WPSD;;;AU)"
    "(A;;CCDCLCSWRPWPDTLOCRSDRCWDWO;;;SY)"
    "(A;;CCDCLCSWRPWPDTLOCRSDRCWDWO;;;BA)"
    "(A;;CCLCSWLOCRRC;;;IU)(A;;CCLCSWLOCRRC;;;SU)"
)
# 解锁用：还原为允许管理员停止/删除（卸载/手动维护前调用）。
SERVICE_SDDL_DEFAULT = (
    "D:"
    "(A;;CCDCLCSWRPWPDTLOCRSDRCWDWO;;;SY)"
    "(A;;CCDCLCSWRPWPDTLOCRSDRCWDWO;;;BA)"
    "(A;;CCLCSWLOCRRC;;;IU)(A;;CCLCSWLOCRRC;;;SU)"
)


def _find_nssm() -> str:
    """查找 nssm.exe"""
    if NSSM_EXE.exists():
        return str(NSSM_EXE)
    # 尝试 PATH 中查找
    import shutil
    nssm = shutil.which("nssm")
    if nssm:
        return nssm
    return ""


def _enable_software_sas() -> None:
    """启用 SoftwareSASGeneration 策略，允许服务调用 SendSAS 触发 Ctrl+Alt+Del。

    值 1 = 仅允许服务生成 SAS（watchdog 以 LocalSystem 运行）。
    """
    try:
        import winreg
        key = winreg.CreateKeyEx(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System",
            0, winreg.KEY_SET_VALUE,
        )
        winreg.SetValueEx(key, "SoftwareSASGeneration", 0, winreg.REG_DWORD, 1)
        winreg.CloseKey(key)
        print("已启用 SoftwareSASGeneration 策略（远程桌面 Ctrl+Alt+Del 可用）")
    except Exception as exc:
        print(f"设置 SoftwareSASGeneration 策略失败（远程 Ctrl+Alt+Del 可能不可用）: {exc}")


def _sc_failure_cmd() -> list:
    """SCM 失败恢复：杀 nssm.exe 后自动重启服务。reset=0 表示失败计数永不重置。"""
    return [
        "sc", "failure", SERVICE_NAME,
        "reset=", "0",
        "actions=", "restart/1000/restart/1000/restart/1000",
    ]


def _sc_sdset_cmd(sddl: str) -> list:
    """设置服务安全描述符（硬化或解锁）。"""
    return ["sc", "sdset", SERVICE_NAME, sddl]


def _guardian_tr() -> str:
    """计划任务 /TR 的可执行串：带引号的私有解释器 + guardian 脚本。"""
    return f'"{PYTHON_EXE}" "{GUARDIAN_SCRIPT}"'


def _schtasks_create_periodic_cmd() -> list:
    """每 1 分钟以 SYSTEM 最高权限运行 guardian。"""
    return [
        "schtasks", "/Create", "/TN", TASK_PERIODIC,
        "/SC", "MINUTE", "/MO", "1",
        "/RU", "SYSTEM", "/RL", "HIGHEST",
        "/TR", _guardian_tr(), "/F",
    ]


def _schtasks_create_logon_cmd() -> list:
    """任意用户登录时运行一次 guardian（覆盖「全部杀光后下次登录」场景）。"""
    return [
        "schtasks", "/Create", "/TN", TASK_LOGON,
        "/SC", "ONLOGON",
        "/RU", "SYSTEM", "/RL", "HIGHEST",
        "/TR", _guardian_tr(), "/F",
    ]


def _apply_resilience_hardening() -> None:
    """install_service 末尾调用：SCM 恢复 + SD 硬化 + 计划任务 + Run 键。
    每步独立 try，单步失败不影响其余（韧性优先，best-effort）。"""
    for builder, label in (
        (_sc_failure_cmd, "sc failure"),
        (lambda: _sc_sdset_cmd(SERVICE_SDDL_HARDENED), "sc sdset(harden)"),
        (_schtasks_create_periodic_cmd, "schtasks periodic"),
        (_schtasks_create_logon_cmd, "schtasks onlogon"),
    ):
        try:
            res = subprocess.run(
                builder(), capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if res.returncode != 0:
                print(f"  [{label}] rc={res.returncode} {(res.stderr or res.stdout or '').strip()[:160]}")
            else:
                print(f"  [{label}] OK")
        except Exception as exc:
            print(f"  [{label}] failed: {exc}")
    # HKLM Run 键（登录兜底）。
    try:
        import winreg
        key = winreg.CreateKeyEx(
            winreg.HKEY_LOCAL_MACHINE, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE,
        )
        winreg.SetValueEx(key, RUN_KEY_NAME, 0, winreg.REG_SZ, _guardian_tr())
        winreg.CloseKey(key)
        print("  [run key] OK")
    except Exception as exc:
        print(f"  [run key] failed: {exc}")


def install_service():
    """注册为 Windows 服务"""
    nssm = _find_nssm()
    if not nssm:
        print(f"错误: 找不到 nssm.exe")
        print(f"请下载 nssm 并放到 {NSSM_EXE.parent}/ 目录下")
        print(f"下载地址: https://nssm.cc/download")
        sys.exit(1)

    print(f"正在注册服务: {SERVICE_NAME}")

    cmds = [
        # 安装服务（Application 和 AppParameters 分开设置，避免路径含空格时被截断）
        [nssm, "install", SERVICE_NAME, PYTHON_EXE],
        # 设置脚本参数（显式加引号，防止路径含空格被拆分）
        [nssm, "set", SERVICE_NAME, "AppParameters", f'"{WATCHDOG_SCRIPT}"'],
        # 设置显示名称
        [nssm, "set", SERVICE_NAME, "DisplayName", SERVICE_DISPLAY_NAME],
        # 设置描述
        [nssm, "set", SERVICE_NAME, "Description", SERVICE_DESCRIPTION],
        # 设置工作目录
        [nssm, "set", SERVICE_NAME, "AppDirectory", str(BASE_DIR)],
        # 设置日志 + 在线滚转（nssm 支持：文件达到 AppRotateBytes 时改名为 .log.<timestamp>）
        [nssm, "set", SERVICE_NAME, "AppStdout", str(LOG_DIR / "service-stdout.log")],
        [nssm, "set", SERVICE_NAME, "AppStderr", str(LOG_DIR / "service-stderr.log")],
        [nssm, "set", SERVICE_NAME, "AppRotateFiles", "1"],
        [nssm, "set", SERVICE_NAME, "AppRotateOnline", "1"],
        [nssm, "set", SERVICE_NAME, "AppRotateBytes", str(5 * 1024 * 1024)],
        # 崩溃后自动重启
        [nssm, "set", SERVICE_NAME, "AppExit", "Default", "Restart"],
        # 重启延迟 5 秒
        [nssm, "set", SERVICE_NAME, "AppRestartDelay", "5000"],
        # 自动启动
        [nssm, "set", SERVICE_NAME, "Start", "SERVICE_AUTO_START"],
        # 以 SYSTEM 账户运行
        [nssm, "set", SERVICE_NAME, "ObjectName", "LocalSystem"],
    ]

    for cmd in cmds:
        result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if result.returncode != 0 and "already exists" not in (result.stderr or ""):
            action = cmd[1]
            print(f"  [{action}] {(result.stdout or '').strip() or (result.stderr or '').strip()}")

    # 启用 SAS 策略（远程桌面 Ctrl+Alt+Del）
    _enable_software_sas()

    # 韧性硬化：SCM 恢复动作 + 服务 SD 拒绝管理员停止/删除 + SYSTEM 计划任务 + Run 键
    print("正在应用韧性硬化（SCM 恢复 / 拒停服务 / 计划任务 / Run 键）...")
    _apply_resilience_hardening()

    # 启动服务
    subprocess.run([nssm, "start", SERVICE_NAME], capture_output=True)
    print(f"服务 {SERVICE_NAME} 已注册并启动")
    print(f"日志目录: {LOG_DIR}")


def _run_quiet(argv: list) -> int:
    try:
        res = subprocess.run(
            argv, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return res.returncode
    except Exception as exc:
        print(f"  cmd failed {argv[:2]}: {exc}")
        return -1


def unlock_service() -> None:
    """还原服务 SD 为默认（允许管理员停止/删除）。卸载或手动维护前调用——
    硬化后即便管理员运行 nssm stop 也会被拒，必须先解锁。"""
    rc = _run_quiet(_sc_sdset_cmd(SERVICE_SDDL_DEFAULT))
    print(f"  [unlock sdset] rc={rc}")


def _remove_guardian_artifacts() -> None:
    """删除计划任务（周期+登录）与 Run 键。best-effort。"""
    for tn in (TASK_PERIODIC, TASK_LOGON):
        rc = _run_quiet(["schtasks", "/Delete", "/TN", tn, "/F"])
        print(f"  [del task {tn}] rc={rc}")
    try:
        import winreg
        key = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE,
        )
        try:
            winreg.DeleteValue(key, RUN_KEY_NAME)
        finally:
            winreg.CloseKey(key)
        print("  [del run key] OK")
    except FileNotFoundError:
        pass
    except Exception as exc:
        print(f"  [del run key] {exc}")


def _terminate_main_processes() -> None:
    """卸载收尾：终止仍在运行的 main_new.py 客户端进程（按命令行定位 PID，排除卸载器
    自身）。否则 main 进程会持续运行到下次重启——服务/计划任务虽已移除，但用户态客户端
    还在。PAUSE_FLAG 已在卸载开头置位，杀掉后不会被重新拉起。"""
    my_pid = os.getpid()
    pids: set = set()
    try:
        res = subprocess.run(
            ["wmic", "process", "get", "ProcessId,CommandLine", "/format:csv"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        for line in (res.stdout or "").splitlines():
            low = line.lower()
            # 必须是 python 启动的 main_new.py（排除 notepad/编辑器等命令行里恰好含
            # main_new.py 的无关进程，避免误杀 /F）。
            if "main_new.py" not in low or "python" not in low:
                continue
            # wmic CSV 格式: Node,CommandLine,ProcessId —— PID 总是最后一段（不含逗号）
            parts = line.strip().split(",")
            if len(parts) < 2:
                continue
            try:
                pid = int(parts[-1].strip())
            except ValueError:
                continue
            if pid and pid != my_pid:
                pids.add(pid)
    except Exception as exc:
        print(f"  枚举 main 进程失败（跳过）: {exc}")
        return
    if not pids:
        print("  未发现运行中的 main 进程")
        return
    for pid in pids:
        rc = _run_quiet(["taskkill", "/F", "/PID", str(pid)])
        print(f"  [kill main pid={pid}] rc={rc}")


def uninstall_service():
    """卸载 Windows 服务；安装器管理的客户端须先验证独立卸载密码。"""
    from tools.client_windows.security import require_legacy_authorization
    require_legacy_authorization(BASE_DIR)
    nssm = _find_nssm()
    if not nssm:
        print("错误: 找不到 nssm.exe")
        sys.exit(1)

    # 先暂停守护：main 的监控线程与 guardian 计划任务都尊重 PAUSE_FLAG，
    # 暂停后它们不会在卸载过程中把服务重新 sc start / 重装。
    print("暂停守护（卸载窗口内阻止自愈重启）...")
    try:
        pause_watchdog()
    except Exception as _e:
        print(f"  暂停守护失败（继续卸载）: {_e}")
    print("先解锁服务安全描述符（否则硬化状态下无法停止）...")
    unlock_service()
    print("清理 guardian 计划任务与 Run 键...")
    _remove_guardian_artifacts()

    print(f"正在停止并卸载服务: {SERVICE_NAME}")
    subprocess.run([nssm, "stop", SERVICE_NAME], capture_output=True)
    result = subprocess.run([nssm, "remove", SERVICE_NAME, "confirm"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    print((result.stdout or "").strip() or (result.stderr or "").strip() or "服务已卸载")
    print("终止仍在运行的客户端主进程与原生服务进程（立即生效，无需重启）...")
    _stop_native_service(None)
    _terminate_main_processes()


def show_status():
    """显示服务状态"""
    nssm = _find_nssm()
    if not nssm:
        print("错误: 找不到 nssm.exe")
        sys.exit(1)

    result = subprocess.run([nssm, "status", SERVICE_NAME], capture_output=True, text=True, encoding="utf-8", errors="replace")
    status = (result.stdout or "").strip()
    print(f"服务: {SERVICE_NAME}")
    print(f"状态: {status}")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        arg = sys.argv[1].lower().lstrip("-")
        if arg == "install":
            install_service()
        elif arg == "uninstall":
            uninstall_service()
        elif arg == "status":
            show_status()
        elif arg == "unlock":
            unlock_service()
        elif arg == "print-auth-hints":
            sys.exit(_cli_print_auth_hints())
        else:
            print(__doc__)
    else:
        run_watchdog()
