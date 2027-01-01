"""系统控制模块：关机、重启、注销、睡眠、修改计算机名、音量控制、打开网页"""
import ctypes
import ctypes.wintypes as wintypes
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time

try:
    import winreg  # type: ignore[import-not-found]
except ImportError:  # non-Windows (Linux student client) — winreg absent
    winreg = None  # type: ignore[assignment]

from .base import BaseClientModule

logger = logging.getLogger(__name__)


# ===================== Volume control helper script =====================
# 独立的 Python 脚本，由 CreateProcessAsUserW 以用户身份启动。
# 使用纯 ctypes COM 调用 Windows Core Audio API，避免 PowerShell COM 线程模型问题。

_VOLUME_HELPER_SCRIPT = r'''
"""Volume control helper - runs as the interactive user.

Uses pure ctypes COM vtable calls to Windows Core Audio API.
Each COM method has an explicit CFUNCTYPE prototype to avoid ctypes issues.
"""
import ctypes
import ctypes.wintypes as wintypes
import json
import sys

ole32 = ctypes.windll.ole32
ole32.CoInitializeEx(None, 0x0)  # COINIT_APARTMENTTHREADED (STA)

# --- COM GUID ---
class GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
                 ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]

def _mkguid(s):
    import uuid
    u = uuid.UUID(s)
    return GUID(u.time_low, u.time_mid, u.time_hi_version,
                (ctypes.c_ubyte * 8)(*u.bytes[8:]))

CLSID_MMDeviceEnumerator = _mkguid("BCDE0395-E52F-467C-8E3D-C4579291692E")
IID_IMMDeviceEnumerator  = _mkguid("A95664D2-9614-4F35-A746-DE8DB63617E6")
IID_IAudioEndpointVolume = _mkguid("5CDF2C82-841E-4546-9722-0CF74078229A")
IID_IAudioEndpointVolumeCallback = _mkguid("657804FA-D6AD-4496-8A60-352752AF4F89")
IID_IUnknown = _mkguid("00000000-0000-0000-C000-000000000046")

PTR = ctypes.POINTER

def _get_vtbl_func(obj_ptr, index, restype, *argtypes):
    """Get a COM vtable function with explicit prototype."""
    vtbl_ptr = ctypes.cast(obj_ptr, PTR(ctypes.c_void_p))[0]
    func_addr = ctypes.cast(vtbl_ptr, PTR(ctypes.c_void_p))[index]
    functype = ctypes.CFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return functype(func_addr)

def get_audio_endpoint_volume():
    """Get IAudioEndpointVolume for the default render device."""
    # CoCreateInstance
    p = ctypes.c_void_p()
    hr = ole32.CoCreateInstance(ctypes.byref(CLSID_MMDeviceEnumerator), None, 0x17,
                                 ctypes.byref(IID_IMMDeviceEnumerator), ctypes.byref(p))
    if hr != 0:
        raise OSError(f"CoCreateInstance failed: 0x{hr & 0xFFFFFFFF:08X}")

    # IMMDeviceEnumerator::GetDefaultAudioEndpoint(eRender=0, eMultimedia=1, &device)
    # vtable: IUnknown(0,1,2) + GetDefaultAudioEndpoint(3) + GetDevice(4) + ...
    # Actually the vtable for IMMDeviceEnumerator is:
    #   0: QueryInterface, 1: AddRef, 2: Release,
    #   3: EnumAudioEndpoints, 4: GetDefaultAudioEndpoint, 5: GetDevice, ...
    device = ctypes.c_void_p()
    fn = _get_vtbl_func(p, 4, ctypes.c_long,
                         ctypes.c_int, ctypes.c_int, PTR(ctypes.c_void_p))
    hr = fn(p, 0, 1, ctypes.byref(device))
    if hr != 0:
        raise OSError(f"GetDefaultAudioEndpoint failed: 0x{hr & 0xFFFFFFFF:08X}")

    # IMMDevice::Activate(iid, CLSCTX_ALL, NULL, &epv)
    # vtable: IUnknown(0,1,2) + Activate(3) + ...
    epv = ctypes.c_void_p()
    fn = _get_vtbl_func(device, 3, ctypes.c_long,
                         PTR(GUID), ctypes.c_uint, ctypes.c_void_p, PTR(ctypes.c_void_p))
    hr = fn(device, ctypes.byref(IID_IAudioEndpointVolume), 0x17, None, ctypes.byref(epv))
    if hr != 0:
        raise OSError(f"Activate failed: 0x{hr & 0xFFFFFFFF:08X}")
    return epv

# IAudioEndpointVolume vtable (after IUnknown 0-2):
#  3: RegisterControlChangeNotify    9: GetMasterVolumeLevelScalar
#  4: UnregisterControlChangeNotify  10: SetChannelVolumeLevel
#  5: GetChannelCount                11: SetChannelVolumeLevelScalar
#  6: SetMasterVolumeLevel           12: GetChannelVolumeLevel
#  7: SetMasterVolumeLevelScalar     13: GetChannelVolumeLevelScalar
#  8: GetMasterVolumeLevel           14: SetMute
#                                    15: GetMute

def set_volume(epv, level):
    # SetMasterVolumeLevelScalar(float level, GUID* ctx)
    fn = _get_vtbl_func(epv, 7, ctypes.c_long, ctypes.c_float, PTR(GUID))
    g = GUID()
    return fn(epv, level, ctypes.byref(g))

def get_volume(epv):
    # GetMasterVolumeLevelScalar(float* level)
    fn = _get_vtbl_func(epv, 9, ctypes.c_long, PTR(ctypes.c_float))
    val = ctypes.c_float()
    fn(epv, ctypes.byref(val))
    return val.value

def set_mute(epv, mute):
    # SetMute(BOOL mute, GUID* ctx)
    fn = _get_vtbl_func(epv, 14, ctypes.c_long, ctypes.c_int, PTR(GUID))
    g = GUID()
    return fn(epv, 1 if mute else 0, ctypes.byref(g))

def get_mute(epv):
    # GetMute(BOOL* mute)
    fn = _get_vtbl_func(epv, 15, ctypes.c_long, PTR(ctypes.c_int))
    val = ctypes.c_int()
    fn(epv, ctypes.byref(val))
    return bool(val.value)

if __name__ == "__main__":
    action = sys.argv[1]
    out_file = sys.argv[2]
    result = {}
    try:
        epv = get_audio_endpoint_volume()
        if action == "set":
            level = float(sys.argv[3])
            before = get_volume(epv)
            hr = set_volume(epv, max(0.0, min(1.0, level)))
            after = get_volume(epv)
            # FAILED(hr) 约定: 高位为 1 (即有符号 < 0) 才是失败; S_FALSE(0x1) 是成功.
            if hr < 0:
                result = {"ok": False, "error": f"SetVolume hr=0x{hr & 0xFFFFFFFF:08X}"}
            else:
                result = {"ok": True, "before": round(before, 3), "after": round(after, 3)}
        elif action == "mute":
            was = get_mute(epv)
            hr = set_mute(epv, True)
            now = get_mute(epv)
            if hr < 0:
                result = {"ok": False, "error": f"SetMute hr=0x{hr & 0xFFFFFFFF:08X}"}
            else:
                result = {"ok": True, "was_muted": was, "now_muted": now}
        elif action == "unmute":
            was = get_mute(epv)
            hr = set_mute(epv, False)
            now = get_mute(epv)
            if hr < 0:
                result = {"ok": False, "error": f"SetMute hr=0x{hr & 0xFFFFFFFF:08X}"}
            else:
                result = {"ok": True, "was_muted": was, "now_muted": now}
        elif action == "daemon":
            # daemon <out_file> <parent_pid> <target_volume_or_-1> <target_mute_-1_0_1>
            parent_pid = int(sys.argv[3])
            target_vol = float(sys.argv[4])
            target_mute = int(sys.argv[5])

            HRESULT = ctypes.c_long
            LPVOID = ctypes.c_void_p

            QI_FN = ctypes.CFUNCTYPE(HRESULT, LPVOID, PTR(GUID), PTR(LPVOID))
            ADDREF_FN = ctypes.CFUNCTYPE(ctypes.c_ulong, LPVOID)
            RELEASE_FN = ctypes.CFUNCTYPE(ctypes.c_ulong, LPVOID)
            ONNOTIFY_FN = ctypes.CFUNCTYPE(HRESULT, LPVOID, LPVOID)

            class _Vtbl(ctypes.Structure):
                _fields_ = [
                    ("QueryInterface", QI_FN),
                    ("AddRef", ADDREF_FN),
                    ("Release", RELEASE_FN),
                    ("OnNotify", ONNOTIFY_FN),
                ]

            class _Obj(ctypes.Structure):
                _fields_ = [("lpVtbl", PTR(_Vtbl))]

            _busy = [False]
            _guid_size = ctypes.sizeof(GUID)
            _iunk_bytes = ctypes.string_at(ctypes.byref(IID_IUnknown), _guid_size)
            _icb_bytes = ctypes.string_at(
                ctypes.byref(IID_IAudioEndpointVolumeCallback), _guid_size)

            def _enforce():
                if _busy[0]:
                    return
                _busy[0] = True
                try:
                    if target_vol >= 0:
                        set_volume(epv, target_vol)
                    if target_mute >= 0:
                        set_mute(epv, bool(target_mute))
                except Exception:
                    pass
                finally:
                    _busy[0] = False

            def _on_notify(this, pdata):
                _enforce()
                return 0

            def _qi(this, riid, ppv):
                try:
                    riid_bytes = ctypes.string_at(riid, _guid_size)
                    if riid_bytes == _iunk_bytes or riid_bytes == _icb_bytes:
                        ctypes.cast(ppv, PTR(LPVOID))[0] = this
                        return 0
                    ctypes.cast(ppv, PTR(LPVOID))[0] = None
                    return 0x80004002  # E_NOINTERFACE
                except Exception:
                    return 0x80004002

            def _addref(this):
                return 2

            def _release(this):
                return 1

            qi_fn = QI_FN(_qi)
            ar_fn = ADDREF_FN(_addref)
            rl_fn = RELEASE_FN(_release)
            on_fn = ONNOTIFY_FN(_on_notify)

            vtbl = _Vtbl(qi_fn, ar_fn, rl_fn, on_fn)
            obj = _Obj(ctypes.pointer(vtbl))
            obj_ptr = ctypes.cast(ctypes.pointer(obj), LPVOID)

            # Keep refs alive (avoid GC of CFUNCTYPE callbacks)
            _keepalive = (qi_fn, ar_fn, rl_fn, on_fn, vtbl, obj)

            # RegisterControlChangeNotify (vtable index 3)
            reg_fn = _get_vtbl_func(epv, 3, HRESULT, LPVOID)
            hr = reg_fn(epv, obj_ptr)
            if hr < 0:
                result = {"ok": False, "error": f"Register hr=0x{hr & 0xFFFFFFFF:08X}"}
            else:
                # initial enforcement
                _enforce()
                result = {"ok": True}

            # write status file so parent knows we're up
            with open(out_file, "w", encoding="utf-8") as f:
                json.dump(result, f)

            if hr >= 0:
                # Wait for parent to die, then unregister and exit.
                # PROCESS_SYNCHRONIZE from a lower-integrity daemon (user token
                # from explorer.exe) to an elevated parent fails with access
                # denied — we must not treat that as "parent is gone".
                # PROCESS_QUERY_LIMITED_INFORMATION is allowed across integrity
                # levels and supports GetExitCodeProcess, so poll with it as a
                # fallback.
                import time as _time
                kernel32 = ctypes.windll.kernel32
                PROCESS_SYNCHRONIZE = 0x00100000
                PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
                STILL_ACTIVE = 259
                ERROR_INVALID_PARAMETER = 87
                h = kernel32.OpenProcess(PROCESS_SYNCHRONIZE, False, parent_pid)
                if h:
                    kernel32.WaitForSingleObject(h, 0xFFFFFFFF)
                    kernel32.CloseHandle(h)
                else:
                    while True:
                        h2 = kernel32.OpenProcess(
                            PROCESS_QUERY_LIMITED_INFORMATION, False, parent_pid)
                        if h2:
                            exit_code = wintypes.DWORD(0)
                            kernel32.GetExitCodeProcess(h2, ctypes.byref(exit_code))
                            kernel32.CloseHandle(h2)
                            if exit_code.value != STILL_ACTIVE:
                                break
                        else:
                            err = kernel32.GetLastError()
                            if err == ERROR_INVALID_PARAMETER:
                                # PID truly no longer exists
                                break
                            # Access denied but process alive; keep polling.
                        _time.sleep(2.0)
                # UnregisterControlChangeNotify (vtable index 4)
                unreg_fn = _get_vtbl_func(epv, 4, HRESULT, LPVOID)
                try:
                    unreg_fn(epv, obj_ptr)
                except Exception:
                    pass
                _ = _keepalive  # noqa
                import os as _os
                _os._exit(0)
            else:
                import os as _os
                _os._exit(1)
        else:
            result = {"ok": False, "error": f"unknown action: {action}"}
    except Exception as e:
        result = {"ok": False, "error": str(e)}
    finally:
        try:
            ole32.CoUninitialize()
        except Exception:
            pass
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(result, f)
'''


def _grant_user_read(path: str) -> None:
    """Grant "Authenticated Users" read access to a file.

    When the client runs as SYSTEM (Windows service), ``tempfile.mkstemp``
    places files under ``C:\\Windows\\TEMP\\`` with DACLs that only grant
    SYSTEM and Administrators access (CREATOR OWNER = SYSTEM). The volume
    helper is then spawned under the interactive user's UAC-limited token
    (from explorer.exe) and ``python.exe`` can't even open the script,
    exiting with code 2 before executing any Python. Fix by granting the
    well-known "Authenticated Users" SID (S-1-5-11) read access.
    """
    try:
        subprocess.run(
            ["icacls", path, "/grant", "*S-1-5-11:R"],
            capture_output=True, text=True, timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except Exception as e:
        logger.warning("[volume] icacls grant read failed for %s: %s", path, e)


def _get_user_token():
    """获取当前活跃用户桌面会话的 token（从 explorer.exe 借用）。

    当客户端以 SYSTEM 身份运行在用户会话中时，音频 COM 接口绑定 token 而非 session，
    因此需要用用户 token 启动子进程才能操作用户的音频端点。
    返回 token handle（调用方需 CloseHandle），失败返回 None。
    """
    kernel32 = ctypes.windll.kernel32
    advapi32 = ctypes.windll.advapi32

    PROCESS_QUERY_INFORMATION = 0x0400
    TOKEN_DUPLICATE = 0x0002
    TOKEN_QUERY = 0x0008
    TOKEN_ASSIGN_PRIMARY = 0x0001
    TOKEN_ADJUST_DEFAULT = 0x0080
    TOKEN_ADJUST_SESSIONID = 0x0100
    SecurityImpersonation = 2
    TokenPrimary = 1

    # 找到 explorer.exe 的 PID
    try:
        import psutil
        explorer_pids = [
            p.pid for p in psutil.process_iter(["name"])
            if (p.info["name"] or "").lower() == "explorer.exe"
        ]
    except ImportError:
        try:
            out = subprocess.check_output(
                ["tasklist", "/FI", "IMAGENAME eq explorer.exe", "/FO", "CSV", "/NH"],
                text=True, creationflags=subprocess.CREATE_NO_WINDOW,
            )
            explorer_pids = []
            for line in out.strip().splitlines():
                parts = line.replace('"', '').split(',')
                if len(parts) >= 2:
                    try:
                        explorer_pids.append(int(parts[1]))
                    except ValueError:
                        pass
        except Exception:
            explorer_pids = []

    if not explorer_pids:
        logger.warning("[volume] no explorer.exe found, cannot get user token")
        return None

    HANDLE = wintypes.HANDLE

    for pid in explorer_pids:
        h_process = kernel32.OpenProcess(PROCESS_QUERY_INFORMATION, False, pid)
        if not h_process:
            continue
        try:
            h_token = HANDLE(0)
            if not advapi32.OpenProcessToken(
                h_process, TOKEN_DUPLICATE | TOKEN_QUERY, ctypes.byref(h_token)
            ):
                continue
            try:
                h_dup = HANDLE(0)
                if advapi32.DuplicateTokenEx(
                    h_token,
                    TOKEN_ASSIGN_PRIMARY | TOKEN_DUPLICATE | TOKEN_QUERY
                    | TOKEN_ADJUST_DEFAULT | TOKEN_ADJUST_SESSIONID,
                    None, SecurityImpersonation, TokenPrimary, ctypes.byref(h_dup),
                ):
                    logger.debug("[volume] got user token from explorer.exe PID=%d", pid)
                    return h_dup
            finally:
                kernel32.CloseHandle(h_token)
        finally:
            kernel32.CloseHandle(h_process)

    logger.warning("[volume] failed to get user token from any explorer.exe")
    return None


def _run_volume_helper(action: str, level: float = 0.0) -> dict:
    """以用户身份运行音量控制辅助脚本。

    将辅助脚本写入临时 .py 文件，通过 CreateProcessAsUserW 以用户 token 启动，
    结果通过 JSON 文件回传。
    """
    import json as _json
    import sys as _sys

    kernel32 = ctypes.windll.kernel32

    # 准备临时文件
    fd_script, script_path = tempfile.mkstemp(suffix=".py", prefix="vol_helper_")
    fd_out, out_path = tempfile.mkstemp(suffix=".json", prefix="vol_result_")
    os.close(fd_out)
    # Drop the placeholder so the helper can recreate it as the user; otherwise
    # a SYSTEM-owned file in C:\Windows\TEMP blocks the user's write reopen.
    try:
        os.unlink(out_path)
    except OSError:
        pass

    try:
        with os.fdopen(fd_script, "w", encoding="utf-8") as f:
            f.write(_VOLUME_HELPER_SCRIPT)

        python_exe = _sys.executable
        args = [action, out_path]
        if action == "set":
            args.append(str(level))

        # 尝试获取用户 token（以用户身份运行 COM 音频操作）
        user_token = _get_user_token()

        if user_token is not None:
            _grant_user_read(script_path)
            result = _run_as_user(user_token, python_exe, script_path, args)
        else:
            logger.info("[volume] no user token, running directly")
            result = _run_direct(python_exe, script_path, args)

        if not result["ok"]:
            return result

        # 读取 JSON 结果
        try:
            with open(out_path, "r", encoding="utf-8") as f:
                data = _json.load(f)
            logger.info("[volume] helper result: %s", data)
            return data
        except Exception as e:
            logger.error("[volume] failed to read helper result: %s", e)
            return {"ok": False, "error": f"failed to read result: {e}"}
    finally:
        for p in (script_path, out_path):
            try:
                os.unlink(p)
            except OSError:
                pass


def _run_as_user(user_token, python_exe: str, script_path: str, args: list) -> dict:
    """通过 CreateProcessAsUserW 以用户身份运行辅助脚本。"""
    kernel32 = ctypes.windll.kernel32
    advapi32 = ctypes.windll.advapi32

    CREATE_NO_WINDOW = 0x08000000
    NORMAL_PRIORITY_CLASS = 0x00000020
    STARTF_USESHOWWINDOW = 0x00000001

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD), ("lpReserved", ctypes.c_wchar_p),
            ("lpDesktop", ctypes.c_wchar_p), ("lpTitle", ctypes.c_wchar_p),
            ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
            ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
            ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
            ("wShowWindow", ctypes.c_ushort), ("cbReserved2", ctypes.c_ushort),
            ("lpReserved2", ctypes.c_void_p), ("hStdInput", wintypes.HANDLE),
            ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE),
        ]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
            ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD),
        ]

    si = STARTUPINFOW()
    si.cb = ctypes.sizeof(STARTUPINFOW)
    si.lpDesktop = "winsta0\\default"
    si.dwFlags = STARTF_USESHOWWINDOW
    si.wShowWindow = 0
    pi = PROCESS_INFORMATION()

    args_str = " ".join(f'"{a}"' for a in args)
    cmd = f'"{python_exe}" "{script_path}" {args_str}'

    try:
        ok = advapi32.CreateProcessAsUserW(
            user_token, None, cmd, None, None, False,
            CREATE_NO_WINDOW | NORMAL_PRIORITY_CLASS,
            None, None, ctypes.byref(si), ctypes.byref(pi),
        )
        if not ok:
            err_code = kernel32.GetLastError()
            logger.error("[volume] CreateProcessAsUserW failed, err=%d", err_code)
            return {"ok": False, "error": f"CreateProcessAsUserW failed (err={err_code})"}

        kernel32.WaitForSingleObject(pi.hProcess, 20000)
        exit_code = wintypes.DWORD(0)
        kernel32.GetExitCodeProcess(pi.hProcess, ctypes.byref(exit_code))
        kernel32.CloseHandle(pi.hProcess)
        kernel32.CloseHandle(pi.hThread)

        if exit_code.value != 0:
            logger.error("[volume] user process exited with code %d", exit_code.value)
            return {"ok": False, "error": f"helper exit code {exit_code.value}"}

        return {"ok": True}
    finally:
        kernel32.CloseHandle(user_token)


def _run_direct(python_exe: str, script_path: str, args: list) -> dict:
    """直接以当前进程身份运行辅助脚本。"""
    try:
        result = subprocess.run(
            [python_exe, script_path] + args,
            capture_output=True, text=True, timeout=20,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if result.returncode != 0:
            err = (result.stderr or result.stdout or "").strip()
            logger.error("[volume] direct helper failed (rc=%d): %s", result.returncode, err)
            return {"ok": False, "error": err or f"helper exit code {result.returncode}"}
        return {"ok": True}
    except subprocess.TimeoutExpired:
        logger.error("[volume] helper timeout (20s)")
        return {"ok": False, "error": "helper timeout (20s)"}
    except Exception as e:
        logger.error("[volume] direct helper exception: %s", e)
        return {"ok": False, "error": str(e)}


def _spawn_as_user_no_wait(user_token, python_exe: str, script_path: str, args: list) -> dict:
    """以用户身份启动一个常驻 helper 进程, 立刻返回 (不等待)。"""
    kernel32 = ctypes.windll.kernel32
    advapi32 = ctypes.windll.advapi32

    CREATE_NO_WINDOW = 0x08000000
    NORMAL_PRIORITY_CLASS = 0x00000020
    STARTF_USESHOWWINDOW = 0x00000001

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD), ("lpReserved", ctypes.c_wchar_p),
            ("lpDesktop", ctypes.c_wchar_p), ("lpTitle", ctypes.c_wchar_p),
            ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
            ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
            ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
            ("wShowWindow", ctypes.c_ushort), ("cbReserved2", ctypes.c_ushort),
            ("lpReserved2", ctypes.c_void_p), ("hStdInput", wintypes.HANDLE),
            ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE),
        ]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
            ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD),
        ]

    si = STARTUPINFOW()
    si.cb = ctypes.sizeof(STARTUPINFOW)
    si.lpDesktop = "winsta0\\default"
    si.dwFlags = STARTF_USESHOWWINDOW
    si.wShowWindow = 0
    pi = PROCESS_INFORMATION()

    args_str = " ".join(f'"{a}"' for a in args)
    cmd = f'"{python_exe}" "{script_path}" {args_str}'

    try:
        ok = advapi32.CreateProcessAsUserW(
            user_token, None, cmd, None, None, False,
            CREATE_NO_WINDOW | NORMAL_PRIORITY_CLASS,
            None, None, ctypes.byref(si), ctypes.byref(pi),
        )
        if not ok:
            err_code = kernel32.GetLastError()
            return {"ok": False, "error": f"CreateProcessAsUserW failed (err={err_code})"}
        try:
            kernel32.CloseHandle(pi.hThread)
        except Exception:
            pass
        return {"ok": True, "h_process": pi.hProcess, "pid": pi.dwProcessId}
    finally:
        kernel32.CloseHandle(user_token)


def _spawn_direct_no_wait(python_exe: str, script_path: str, args: list) -> dict:
    """以当前进程身份启动 helper, 不等待。返回 win32 process handle。"""
    try:
        proc = subprocess.Popen(
            [python_exe, script_path] + args,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except Exception as e:
        return {"ok": False, "error": str(e)}
    # 拿到 win32 HANDLE: 用 OpenProcess(PROCESS_TERMINATE | SYNCHRONIZE)
    kernel32 = ctypes.windll.kernel32
    PROCESS_TERMINATE = 0x0001
    PROCESS_SYNCHRONIZE = 0x00100000
    h = kernel32.OpenProcess(PROCESS_TERMINATE | PROCESS_SYNCHRONIZE, False, proc.pid)
    if not h:
        try:
            proc.terminate()
        except Exception:
            pass
        return {"ok": False, "error": f"OpenProcess failed err={kernel32.GetLastError()}"}
    return {"ok": True, "h_process": h, "pid": proc.pid}


# ===================== Browser detection =====================

_BROWSER_SEARCH_PATHS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Mozilla Firefox\firefox.exe",
    r"C:\Program Files (x86)\Mozilla Firefox\firefox.exe",
    r"C:\Program Files (x86)\360\360se6\Application\360se.exe",
    r"C:\Program Files\360\360se6\Application\360se.exe",
    r"C:\Program Files (x86)\Tencent\QQBrowser\QQBrowser.exe",
    r"C:\Program Files\Tencent\QQBrowser\QQBrowser.exe",
    r"C:\Program Files (x86)\SogouExplorer\SogouExplorer.exe",
    r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
    r"C:\Program Files (x86)\BraveSoftware\Brave-Browser\Application\brave.exe",
]

def _browser_registry_keys() -> list:
    """(hive, key_path) 列表：仅 Windows 下有意义。Linux 无 winreg 时返回空列表，
    延迟到调用点求值以避免在模块导入期访问 winreg（此时可能为 None）。"""
    if winreg is None:
        return []
    return [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\firefox.exe"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe"),
    ]


def _find_browser() -> str | None:
    """Find an installed browser executable path."""
    for hive, key_path in _browser_registry_keys():
        try:
            with winreg.OpenKey(hive, key_path, 0, winreg.KEY_READ) as key:
                val, _ = winreg.QueryValueEx(key, "")
                if val and os.path.isfile(val):
                    return val
        except (FileNotFoundError, OSError):
            continue

    for path in _BROWSER_SEARCH_PATHS:
        if os.path.isfile(path):
            return path

    for name in ("chrome", "msedge", "firefox", "brave"):
        found = shutil.which(name)
        if found:
            return found

    return None


# ===================== Volume lock enforcer =====================

class _VolumeLockEnforcer:
    """通过 IAudioEndpointVolumeCallback 事件回调强制音量/静音状态。

    实现方式: 启动一个常驻 helper 子进程, 在子进程内注册 Core Audio 回调,
    任何对音量/静音的修改都会被回调同步纠正回目标值, 杜绝轮询间隙里学生
    拖动音量条造成的断续噪音。子进程同时监听父进程 PID, 父进程崩溃时自动
    退出, 不会残留。
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._active = False
        self._volume: float | None = None
        self._mute: bool | None = None
        self._override_mute: bool | None = None      # 锁屏会话覆盖层(None=无覆盖)
        self._captured_premute: bool | None = None   # 叠加瞬间的系统静音状态(解锁恢复用)
        self._daemon_proc_handle = None  # Win32 HANDLE to daemon process
        self._daemon_pid: int | None = None
        self._daemon_script_path: str | None = None

    def lock(self, volume: float | None = None, mute: bool | None = None) -> dict:
        with self._lock:
            already = self._active
            logger.info(
                "[volume_lock] lock requested: prev(active=%s vol=%s mute=%s override=%s) -> new(vol=%s mute=%s)",
                already, self._volume, self._mute, self._override_mute, volume, mute,
            )
            self._volume = volume
            self._mute = mute
            res = self._apply_effective_locked()
            if not res.get("ok"):
                return res
            return {"ok": True, "already_active": already}

    def unlock(self) -> dict:
        with self._lock:
            self._volume = None
            self._mute = None
            if self._override_mute is not None:
                # 锁屏声音锁定仍在:底层清空但覆盖层继续强制静音
                logger.info("[volume_lock] unlock: base cleared, session override still enforcing mute")
                return self._apply_effective_locked()
            if not self._active:
                logger.info("[volume_lock] unlock: already inactive (no-op)")
                return {"ok": True, "already_inactive": True}
            self._kill_daemon_locked()
            self._active = False
            logger.info("[volume_lock] stopped")
            return {"ok": True}

    def get_status(self) -> dict:
        with self._lock:
            return {
                "locked": self._active,
                "volume": round(self._volume * 100) if self._volume is not None else None,
                "mute": self._mute,
                "session_mute_override": self._override_mute is not None,
                "captured_premute": self._captured_premute,
            }

    def set_session_mute_override(self) -> dict:
        """锁屏声音锁定:叠加会话级强制静音(覆盖层优先于底层约束)。

        仅在"未叠加→叠加"沿捕获锁前静音状态(复用 mute helper 的 was_muted 返回,
        不新加读取通路);sync 重放同一锁屏时幂等,不重新捕获。
        daemon 起不来也返回 ok(enforced=False):至少已一次性静音,不阻断锁屏。
        """
        with self._lock:
            if self._override_mute is not None:
                logger.info("[volume_lock] session override already active (idempotent)")
                return {"ok": True, "already_active": True}
            cap = _run_volume_helper("mute")  # 立即静音 + 捕获锁前状态
            if cap.get("ok"):
                self._captured_premute = bool(cap.get("was_muted"))
            else:
                self._captured_premute = None
                logger.warning("[volume_lock] capture premute failed: %s", cap)
            self._override_mute = True
            res = self._apply_effective_locked()
            if not res.get("ok"):
                logger.error("[volume_lock] session override daemon failed: %s", res)
                return {"ok": True, "enforced": False, "error": res.get("error")}
            logger.info("[volume_lock] session override engaged, captured_premute=%s",
                        self._captured_premute)
            return {"ok": True, "enforced": True}

    def clear_session_mute_override(self) -> dict:
        """揭除锁屏声音锁定:底层约束接管;底层无 mute 约束时恢复捕获的锁前状态。"""
        with self._lock:
            if self._override_mute is None:
                return {"ok": True, "already_inactive": True}
            self._override_mute = None
            captured = self._captured_premute
            self._captured_premute = None
            res = self._apply_effective_locked()  # 先落 daemon(接管或停),再一次性恢复
            restored = None
            if self._mute is None and captured is not None:
                r = _run_volume_helper("mute" if captured else "unmute")
                if r.get("ok"):
                    restored = captured
                else:
                    logger.warning("[volume_lock] restore premute=%s failed: %s", captured, r)
            logger.info(
                "[volume_lock] session override cleared, base(vol=%s mute=%s) restored_premute=%s",
                self._volume, self._mute, restored,
            )
            out = {"ok": True, "restored_premute": restored}
            if not res.get("ok"):
                out["error"] = res.get("error")
            return out

    def has_session_override(self) -> bool:
        with self._lock:
            return self._override_mute is not None

    def _effective_targets_locked(self) -> tuple:
        """生效目标:音量取底层;静音取 覆盖层 ?? 底层。调用方必须已持有 self._lock。"""
        mute = self._override_mute if self._override_mute is not None else self._mute
        return self._volume, mute

    def _apply_effective_locked(self) -> dict:
        """按生效目标重启/停止 daemon。调用方必须已持有 self._lock。"""
        volume, mute = self._effective_targets_locked()
        self._kill_daemon_locked()
        if volume is None and mute is None:
            self._active = False
            logger.info("[volume_lock] no effective targets, daemon stopped")
            return {"ok": True}
        res = self._spawn_daemon_locked(volume, mute)
        if not res.get("ok"):
            self._active = False
            logger.error("[volume_lock] apply effective targets failed: %s", res)
            return res
        self._active = True
        logger.info("[volume_lock] effective applied: volume=%s mute=%s pid=%s",
                    volume, mute, self._daemon_pid)
        return {"ok": True}

    # ------------------------------------------------------------------
    def _spawn_daemon_locked(self, volume: float | None, mute: bool | None) -> dict:
        """启动常驻 helper, 注册 Core Audio 回调。返回 {'ok': bool, ...}。"""
        import json as _json
        import sys as _sys

        target_vol = volume if volume is not None else -1.0
        target_mute = (1 if mute else 0) if mute is not None else -1

        fd_script, script_path = tempfile.mkstemp(suffix=".py", prefix="vol_daemon_")
        fd_out, out_path = tempfile.mkstemp(suffix=".json", prefix="vol_daemon_")
        os.close(fd_out)
        try:
            os.unlink(out_path)  # daemon will create it
        except OSError:
            pass

        try:
            with os.fdopen(fd_script, "w", encoding="utf-8") as f:
                f.write(_VOLUME_HELPER_SCRIPT)
        except Exception as e:
            logger.error("[volume_lock] write daemon script failed: %s", e)
            return {"ok": False, "error": f"write daemon script: {e}"}

        python_exe = _sys.executable
        parent_pid = os.getpid()
        args = ["daemon", out_path, str(parent_pid),
                f"{target_vol:.6f}", str(target_mute)]

        logger.info(
            "[volume_lock] spawn daemon python=%s script=%s target_vol=%.3f target_mute=%d parent_pid=%d",
            python_exe, script_path, target_vol, target_mute, parent_pid,
        )

        user_token = _get_user_token()
        mode = "as_user" if user_token is not None else "direct"
        logger.info("[volume_lock] spawn mode=%s (user token %s)",
                    mode, "obtained" if user_token is not None else "NOT obtained, fallback direct")
        try:
            if user_token is not None:
                _grant_user_read(script_path)
                proc_info = _spawn_as_user_no_wait(user_token, python_exe, script_path, args)
            else:
                proc_info = _spawn_direct_no_wait(python_exe, script_path, args)
        except Exception as e:
            logger.error("[volume_lock] spawn exception: %s", e, exc_info=True)
            try:
                os.unlink(script_path)
            except OSError:
                pass
            return {"ok": False, "error": f"spawn: {e}"}

        if not proc_info.get("ok"):
            logger.error("[volume_lock] spawn failed: %s", proc_info)
            try:
                os.unlink(script_path)
            except OSError:
                pass
            return proc_info

        logger.info("[volume_lock] daemon process started pid=%s, waiting init (5s)",
                    proc_info.get("pid"))

        # 等待 daemon 写出初始状态文件 (最多 5s)
        deadline = time.time() + 5.0
        init_result: dict | None = None
        while time.time() < deadline:
            if os.path.exists(out_path):
                try:
                    with open(out_path, "r", encoding="utf-8") as f:
                        init_result = _json.load(f)
                    break
                except Exception:
                    time.sleep(0.05)
            else:
                time.sleep(0.05)

        if not init_result or not init_result.get("ok"):
            # 检查子进程是否已退出以便区分 "超时" 与 "崩溃"
            exit_code = wintypes.DWORD(0)
            try:
                ctypes.windll.kernel32.GetExitCodeProcess(proc_info["h_process"], ctypes.byref(exit_code))
            except Exception:
                pass
            STILL_ACTIVE = 259
            died = exit_code.value != STILL_ACTIVE
            logger.error(
                "[volume_lock] daemon init failed: init_result=%s exit_code=%d(died=%s) pid=%s script=%s",
                init_result, exit_code.value, died, proc_info.get("pid"), script_path,
            )
            # 启动失败, 杀掉子进程并清理
            try:
                ctypes.windll.kernel32.TerminateProcess(proc_info["h_process"], 1)
            except Exception:
                pass
            try:
                ctypes.windll.kernel32.CloseHandle(proc_info["h_process"])
            except Exception:
                pass
            try:
                os.unlink(script_path)
            except OSError:
                pass
            try:
                os.unlink(out_path)
            except OSError:
                pass
            err = (init_result or {}).get(
                "error",
                f"daemon init timeout (exit_code={exit_code.value})" if died else "daemon init timeout (still running)",
            )
            return {"ok": False, "error": err}

        logger.info("[volume_lock] daemon init ok pid=%s", proc_info.get("pid"))

        # daemon 起来了, 删掉 out_path (脚本文件保留到 daemon 退出再清)
        try:
            os.unlink(out_path)
        except OSError:
            pass

        self._daemon_proc_handle = proc_info["h_process"]
        self._daemon_pid = proc_info.get("pid")
        self._daemon_script_path = script_path
        return {"ok": True}

    def _kill_daemon_locked(self):
        h = self._daemon_proc_handle
        script_path = self._daemon_script_path
        self._daemon_proc_handle = None
        self._daemon_pid = None
        self._daemon_script_path = None
        if h:
            try:
                ctypes.windll.kernel32.TerminateProcess(h, 0)
            except Exception:
                pass
            try:
                ctypes.windll.kernel32.WaitForSingleObject(h, 2000)
            except Exception:
                pass
            try:
                ctypes.windll.kernel32.CloseHandle(h)
            except Exception:
                pass
        if script_path:
            try:
                os.unlink(script_path)
            except OSError:
                pass


# ===================== Module =====================

class SysctlClientModule(BaseClientModule):
    module_name = "sysctl"

    _instance: "SysctlClientModule | None" = None  # 供锁屏声音锁定跨模块联动

    def __init__(self):
        self._volume_lock = _VolumeLockEnforcer()
        SysctlClientModule._instance = self

    @classmethod
    def set_lock_mute_override(cls) -> dict:
        """锁屏声音锁定:叠加会话级强制静音(classroom 模块锁屏时调用)。"""
        inst = cls._instance
        if inst is None:
            return {"ok": False, "error": "sysctl module not initialized"}
        return inst._volume_lock.set_session_mute_override()

    @classmethod
    def clear_lock_mute_override(cls) -> dict:
        """揭除锁屏声音锁定(classroom 模块解锁时调用)。"""
        inst = cls._instance
        if inst is None:
            return {"ok": False, "error": "sysctl module not initialized"}
        return inst._volume_lock.clear_session_mute_override()

    def handle_command(self, action: str, data: dict) -> dict:
        if action == "shutdown":
            return self._shutdown(data)
        if action == "restart":
            return self._restart(data)
        if action == "cancel_shutdown":
            return self._cancel_shutdown(data)
        if action == "logout":
            return self._logout(data)
        if action == "sleep":
            return self._sleep(data)
        if action == "rename":
            return self._rename(data)
        if action == "volume":
            return self._volume(data)
        if action == "volume_lock":
            return self._volume_lock_cmd(data)
        if action == "open_url":
            return self._open_url(data)
        if action == "close_browsers":
            return self._close_browsers(data)
        if action == "send_keys":
            return self._send_keys(data)
        return {"ok": False, "error": f"Unknown action: {action}"}

    # ------------------------------------------------------------------
    @staticmethod
    def _sanitize_reason(reason) -> str:
        """shutdown /c 文本限制 512 字符，且不支持换行。"""
        if not reason:
            return ""
        text = str(reason).replace("\r", " ").replace("\n", " ").strip()
        if not text:
            return ""
        return text[:500]

    def _build_shutdown_cmd(self, flag: str, delay: int, reason: str) -> list:
        cmd = ["shutdown", flag, "/t", str(max(0, int(delay)))]
        if reason:
            # shutdown /c 必须在 /t >= 1 时弹倒计时框才能显示理由
            cmd.extend(["/c", reason])
        return cmd

    def _shutdown(self, data: dict) -> dict:
        delay = data.get("delay", 0)
        reason = self._sanitize_reason(data.get("reason", ""))
        try:
            subprocess.Popen(
                self._build_shutdown_cmd("/s", delay, reason),
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            logger.info("shutdown scheduled delay=%ss reason=%r", delay, reason)
            return {"ok": True, "delay": int(delay), "reason": reason}
        except Exception as e:
            logger.error("shutdown failed: %s", e)
            return {"ok": False, "error": str(e)}

    def _restart(self, data: dict) -> dict:
        delay = data.get("delay", 0)
        reason = self._sanitize_reason(data.get("reason", ""))
        try:
            subprocess.Popen(
                self._build_shutdown_cmd("/r", delay, reason),
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            logger.info("restart scheduled delay=%ss reason=%r", delay, reason)
            return {"ok": True, "delay": int(delay), "reason": reason}
        except Exception as e:
            logger.error("restart failed: %s", e)
            return {"ok": False, "error": str(e)}

    def _cancel_shutdown(self, data: dict) -> dict:
        _ = data
        try:
            result = subprocess.run(
                ["shutdown", "/a"],
                capture_output=True, text=True, timeout=10,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            # shutdown /a 在没有待执行任务时返回非零，但这不是错误
            if result.returncode == 0:
                logger.info("pending shutdown/restart cancelled")
                return {"ok": True, "cancelled": True}
            logger.info("shutdown /a returned %d: %s",
                        result.returncode, (result.stderr or result.stdout).strip())
            return {"ok": True, "cancelled": False, "message": "没有待执行的关机/重启任务"}
        except Exception as e:
            logger.error("cancel shutdown failed: %s", e)
            return {"ok": False, "error": str(e)}

    def _logout(self, data: dict) -> dict:
        try:
            subprocess.Popen(
                ["shutdown", "/l"],
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            return {"ok": True}
        except Exception as e:
            logger.error("logout failed: %s", e)
            return {"ok": False, "error": str(e)}

    def _sleep(self, data: dict) -> dict:
        try:
            subprocess.Popen(
                ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            return {"ok": True}
        except Exception as e:
            logger.error("sleep failed: %s", e)
            return {"ok": False, "error": str(e)}

    def _volume(self, data: dict) -> dict:
        vol_action = data.get("action", "set")
        logger.info("[volume] action=%s data=%s", vol_action, data)
        try:
            if vol_action == "mute":
                res = _run_volume_helper("mute")
                if res.get("ok"):
                    res["action"] = "mute"
                return res
            elif vol_action == "unmute":
                if self._volume_lock.has_session_override():
                    logger.info("[volume] unmute rejected: session mute override active (lock screen)")
                    return {"ok": False, "error": "锁屏声音锁定中"}
                res = _run_volume_helper("unmute")
                if res.get("ok"):
                    res["action"] = "unmute"
                return res
            elif vol_action == "set":
                volume = int(data.get("volume", 50))
                volume = max(0, min(100, volume))
                level = volume / 100.0
                res = _run_volume_helper("set", level)
                if res.get("ok"):
                    res["action"] = "set"
                    res["volume"] = volume
                return res
            else:
                return {"ok": False, "error": f"Unknown volume action: {vol_action}"}
        except Exception as e:
            logger.error("volume control failed: %s", e)
            return {"ok": False, "error": str(e)}

    def _volume_lock_cmd(self, data: dict) -> dict:
        lock_action = data.get("action", "lock")
        logger.info("[volume_lock] cmd received action=%s data=%s", lock_action, data)
        if lock_action == "lock":
            volume_raw = data.get("volume")  # 0-100 or None
            mute = data.get("mute")          # True/False or None
            try:
                volume = max(0.0, min(1.0, int(volume_raw) / 100.0)) if volume_raw is not None else None
            except (TypeError, ValueError) as e:
                logger.error("[volume_lock] bad volume value %r: %s", volume_raw, e)
                return {"ok": False, "error": f"bad volume value: {volume_raw!r}"}
            logger.info("[volume_lock] parsed: volume=%s(raw=%s) mute=%s", volume, volume_raw, mute)
            result = self._volume_lock.lock(volume=volume, mute=mute)
            logger.info("[volume_lock] cmd result: %s", result)
            return result
        elif lock_action == "unlock":
            result = self._volume_lock.unlock()
            logger.info("[volume_lock] cmd result: %s", result)
            return result
        logger.warning("[volume_lock] unknown action: %s", lock_action)
        return {"ok": False, "error": f"Unknown volume_lock action: {lock_action}"}

    # 常见浏览器进程名（用于「关闭浏览器」收回引导）
    _BROWSER_PROCS = [
        "chrome.exe", "msedge.exe", "firefox.exe",
        "iexplore.exe", "brave.exe", "opera.exe",
    ]

    @staticmethod
    def _normalize_url(url: str) -> str:
        url = (url or "").strip()
        if url and not url.startswith(("http://", "https://")):
            url = "https://" + url
        return url

    def _find_chromium_browser(self) -> str:
        """定位 Edge / Chrome 可执行文件（kiosk 全屏需要 chromium 内核浏览器）。

        先查注册表 App Paths（最权威，含非默认安装路径），再退回 Program Files
        常见路径。优先 Edge（Win 自带，命中率高），其次 Chrome。找不到返回 ""。
        """
        candidates = ("msedge.exe", "chrome.exe")
        # 1) 注册表 App Paths（HKLM + HKCU）
        for exe in candidates:
            subkey = (
                r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\\" + exe
            )
            for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                try:
                    with winreg.OpenKey(hive, subkey) as k:
                        path, _ = winreg.QueryValueEx(k, None)  # 默认值=完整路径
                        if path and os.path.isfile(path):
                            return path
                except OSError:
                    continue
        # 2) Program Files 常见路径兜底
        prog_dirs = [
            os.environ.get("ProgramFiles", r"C:\Program Files"),
            os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
            os.environ.get("LocalAppData", ""),
        ]
        rel_paths = [
            r"Microsoft\Edge\Application\msedge.exe",
            r"Google\Chrome\Application\chrome.exe",
        ]
        for base in prog_dirs:
            if not base:
                continue
            for rel in rel_paths:
                p = os.path.join(base, rel)
                if os.path.isfile(p):
                    return p
        return ""

    def _open_url(self, data: dict) -> dict:
        # 兼容旧格式（单个 url）与新格式（urls 列表 + mode）
        raw = list(data.get("urls") or [])
        if not raw and data.get("url"):
            raw = [data.get("url")]
        urls = [self._normalize_url(u) for u in raw]
        urls = [u for u in urls if u]
        if not urls:
            return {"ok": False, "error": "url is required"}
        mode = str(data.get("mode") or "normal").strip().lower()

        if mode == "kiosk":
            browser = self._find_chromium_browser()
            if browser:
                try:
                    # 多个 url → 一个 kiosk 窗口里多标签
                    subprocess.Popen(
                        [browser, "--kiosk", "--new-window", *urls],
                        creationflags=subprocess.CREATE_NO_WINDOW,
                    )
                    logger.info(
                        "Opened %d URL(s) in kiosk via %s", len(urls), os.path.basename(browser)
                    )
                    return {"ok": True, "browser": browser, "mode": "kiosk", "urls": urls}
                except Exception as e:
                    logger.error("kiosk launch failed (%s), falling back to default: %s", browser, e)
                    # 落到普通模式兜底
            else:
                logger.warning("kiosk requested but no Chrome/Edge found; falling back to default browser")
            # 降级：普通模式打开，标注 fallback
            fb = self._open_urls_default(urls)
            fb["fallback"] = "no_chromium" if not browser else "kiosk_failed"
            return fb

        return self._open_urls_default(urls)

    def _open_urls_default(self, urls: list) -> dict:
        """用默认浏览器逐个打开（多个 url → 多标签）。explorer.exe 始终运行在用户
        交互桌面，窗口对学生可见。"""
        opened = 0
        last_err = ""
        for url in urls:
            try:
                subprocess.Popen(
                    ["explorer.exe", url],
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                opened += 1
            except Exception as e:
                last_err = str(e)
                logger.error("explorer.exe open URL %s failed: %s", url, e)
        if opened:
            logger.info("Opened %d/%d URL(s) via default browser", opened, len(urls))
            return {"ok": True, "browser": "explorer", "mode": "normal", "opened": opened, "urls": urls}
        return {"ok": False, "error": last_err or "open failed"}

    def _close_browsers(self, data: dict) -> dict:
        """结束常见浏览器进程，收回引导上网。"""
        killed = []
        for name in self._BROWSER_PROCS:
            try:
                r = subprocess.run(
                    ["taskkill", "/F", "/IM", name, "/T"],
                    capture_output=True, timeout=5,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if r.returncode == 0:
                    killed.append(name)
            except Exception as e:
                logger.error("taskkill %s failed: %s", name, e)
        logger.info("close_browsers killed: %s", killed or "none")
        return {"ok": True, "killed": killed}

    def _send_keys(self, data: dict) -> dict:
        """发送按键到当前前台窗口。

        combo=组合键名列表(如 ["ctrl","s"]、["f5"]、["alt","f4"])，或 text=键入文本。
        走 _input_injector（ctypes / user32.SendInput），无 PowerShell 进程开销，
        不与屏幕推流争 CPU、不阻塞事件循环（本模块经 to_thread 调度）。
        """
        combo = data.get("combo")
        text = data.get("text")
        try:
            from ._input_injector import get_input_injector
            inj = get_input_injector()
            if combo:
                keys = [str(k) for k in combo if k]
                if not keys:
                    return {"ok": False, "error": "empty combo"}
                inj.key_combo(keys)
                logger.info("[send_keys] combo=%s", keys)
                return {"ok": True, "combo": keys}
            if text:
                inj.type_unicode(str(text))
                logger.info("[send_keys] typed %d chars", len(str(text)))
                return {"ok": True, "typed": len(str(text))}
            return {"ok": False, "error": "combo or text required"}
        except Exception as e:
            logger.error("send_keys failed: %s", e)
            return {"ok": False, "error": str(e)}

    def _rename(self, data: dict) -> dict:
        new_name = data.get("new_name", "").strip()
        if not new_name:
            return {"ok": False, "error": "new_name is required"}
        if len(new_name) > 15:
            return {"ok": False, "error": "计算机名不能超过15个字符"}

        try:
            result = ctypes.windll.kernel32.SetComputerNameExW(
                5,  # ComputerNamePhysicalDnsHostname
                new_name,
            )
            if not result:
                err_code = ctypes.GetLastError()
                return {"ok": False, "error": f"SetComputerNameExW failed (code {err_code})"}

            try:
                with winreg.OpenKey(
                    winreg.HKEY_LOCAL_MACHINE,
                    r"SYSTEM\CurrentControlSet\Control\ComputerName\ComputerName",
                    0,
                    winreg.KEY_SET_VALUE,
                ) as key:
                    winreg.SetValueEx(key, "ComputerName", 0, winreg.REG_SZ, new_name)
            except Exception as e:
                logger.warning("registry write failed (non-fatal): %s", e)

            logger.info("Computer renamed to: %s (restart needed)", new_name)
            return {"ok": True, "new_name": new_name, "need_restart": True}
        except Exception as e:
            logger.error("rename failed: %s", e)
            return {"ok": False, "error": str(e)}

    # ------------------------------------------------------------------
    def handle_sync(self, action: str, data: dict) -> dict:
        return {"ok": True}

    def get_status(self) -> dict:
        return {"available": True, "volume_lock": self._volume_lock.get_status()}

    def get_config(self) -> dict:
        return {}
