"""锁屏/投屏/考试期间，封堵学生在 Windows 锁屏/登录界面的"无障碍"逃逸路径。

场景：教师投屏/锁屏时，学生按 Win+L 或注销跑到 Windows 锁屏/登录界面，点右下角
"无障碍"按钮启动讲述人/放大镜/屏幕键盘等乱玩。该按钮由 LogonUI 以 SYSTEM 在安全桌面
启动 Utilman.exe（粘滞键则是 sethc.exe 等），普通进程的窗口盖不住、也截不到——唯一可靠
的中和办法是 IFEO（Image File Execution Options）Debugger 重定向：给这些入口 exe 设一个
"立即退出的空操作"作为调试器，点了按钮 → 跑空操作 → 什么也不发生。

受管期间应用，结束后撤销。**必须 fail-open**：任何崩溃/强杀/重启后都要能恢复无障碍，
否则机器会卡在"无障碍永久失效"。为此应用时落一个标志文件，启动时若发现残留标志就无条件
撤销（受管状态若仍有效，服务器重连会重新下发再次锁定）。

需要管理员/SYSTEM 权限写 HKLM；客户端主进程以 SYSTEM 运行，具备该权限。
"""
from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path

logger = logging.getLogger("client.secure_lockdown")

try:
    import winreg
except ImportError:  # 非 Windows（测试环境）
    winreg = None  # type: ignore

# 锁屏/登录界面"无障碍"及相关辅助工具的入口 exe（都由 LogonUI/SYSTEM 启动）。
_IFEO_BASE = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Image File Execution Options"
_EOA_EXES = ["Utilman.exe", "sethc.exe", "osk.exe", "Narrator.exe", "Magnify.exe"]
# IFEO Debugger：Windows 实际执行 `<Debugger> "<原 exe 全路径>"`。cmd /c exit 忽略尾随
# 参数、立即退出 —— 即"点了无障碍 → 啥也没有"。各 Windows 版本都自带，无害可逆。
_NOOP_DEBUGGER = r"cmd.exe /c exit"

# 封堵"逃到锁屏/登录界面"本身的用户级策略（受管期间置 1，结束置 0）：
#   DisableLockWorkstation 禁 Win+L，并移除 Ctrl+Alt+Del 上的"锁定"
#   HideFastUserSwitching  禁"切换用户"
#   NoLogoff               禁"注销"
# 这些是用户级策略：SYSTEM 运行时 HKCU 不是交互用户 hive，必须写 HKLM + HKU\<SID>
# 才能对学生生效（与 syspolicy._write_user_policy_dword 同模式）。
_POLICY_SYSTEM = r"Software\Microsoft\Windows\CurrentVersion\Policies\System"
_POLICY_SYSTEM_HKLM = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System"
_POLICY_EXPLORER = r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer"
_POLICY_EXPLORER_HKLM = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\Explorer"
_ESCAPE_POLICIES = [
    (_POLICY_SYSTEM, _POLICY_SYSTEM_HKLM, "DisableLockWorkstation"),
    (_POLICY_SYSTEM, _POLICY_SYSTEM_HKLM, "HideFastUserSwitching"),
    (_POLICY_EXPLORER, _POLICY_EXPLORER_HKLM, "NoLogoff"),
]

_MARKER = (Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData"))
           / "ClassroomControl" / "client" / "secure_lockdown.marker")

_lock = threading.Lock()
_sources: set[str] = set()


def _set_ifeo(lock: bool) -> bool:
    """对所有无障碍入口 exe 设/撤 IFEO Debugger。返回是否至少成功处理一个。"""
    if winreg is None:
        logger.warning("_set_ifeo: 非 Windows，跳过")
        return False
    wrote = False
    for exe in _EOA_EXES:
        key_path = _IFEO_BASE + "\\" + exe
        try:
            if lock:
                with winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, key_path, 0,
                                        winreg.KEY_SET_VALUE) as k:
                    winreg.SetValueEx(k, "Debugger", 0, winreg.REG_SZ, _NOOP_DEBUGGER)
                wrote = True
            else:
                try:
                    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path, 0,
                                        winreg.KEY_SET_VALUE) as k:
                        winreg.DeleteValue(k, "Debugger")
                    wrote = True
                except FileNotFoundError:
                    pass
        except PermissionError:
            logger.error("IFEO %s 无权限（需管理员/SYSTEM）", exe)
        except OSError:
            logger.exception("IFEO %s 写入失败", exe)
    return wrote


def _write_user_policy_dword(subkey: str, subkey_hklm: str, name: str, value: int) -> None:
    """把一个用户级策略 DWORD 写到 HKLM + 所有真实用户 HKU\\<SID>。"""
    if winreg is None:
        return
    try:
        with winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, subkey_hklm, 0,
                                winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, name, 0, winreg.REG_DWORD, value)
    except PermissionError:
        logger.error("HKLM %s\\%s 无权限（需管理员/SYSTEM）", subkey_hklm, name)
    except OSError:
        logger.exception("HKLM %s\\%s 写入失败", subkey_hklm, name)
    try:
        with winreg.OpenKey(winreg.HKEY_USERS, "", 0,
                            winreg.KEY_ENUMERATE_SUB_KEYS) as users:
            i = 0
            while True:
                try:
                    sid = winreg.EnumKey(users, i)
                except OSError:
                    break
                i += 1
                if not sid.startswith("S-1-5-21-") or sid.endswith("_Classes"):
                    continue
                try:
                    with winreg.CreateKeyEx(winreg.HKEY_USERS, sid + "\\" + subkey,
                                            0, winreg.KEY_SET_VALUE) as k:
                        winreg.SetValueEx(k, name, 0, winreg.REG_DWORD, value)
                except OSError:
                    logger.debug("HKU\\%s\\%s 写入失败", sid, name, exc_info=True)
    except OSError:
        logger.debug("枚举 HKU 失败", exc_info=True)


def _set_policies(lock: bool) -> None:
    """受管期间禁/启 Win+L、切换用户、注销（置 1/0）。"""
    val = 1 if lock else 0
    for sub, sub_hklm, name in _ESCAPE_POLICIES:
        _write_user_policy_dword(sub, sub_hklm, name, val)


def _write_marker(active: bool) -> None:
    try:
        _MARKER.parent.mkdir(parents=True, exist_ok=True)
        if active:
            _MARKER.write_text(json.dumps({"active": True}), encoding="utf-8")
        elif _MARKER.exists():
            _MARKER.unlink()
    except OSError:
        logger.exception("写 secure_lockdown 标志失败")


def apply_lockdown(source: str) -> dict:
    """某来源（lock/broadcast/exam）请求封堵无障碍逃逸路径。引用计数，首个来源生效。"""
    with _lock:
        first = not _sources
        _sources.add(source)
        if not first:
            logger.info("无障碍逃逸锁定已在生效，叠加来源 %s", source)
            return {"ok": True, "already_active": True}
        ok = _set_ifeo(True)
        _set_policies(True)
        _write_marker(True)
        logger.info("无障碍逃逸锁定已应用 (source=%s, ifeo_ok=%s)", source, ok)
        return {"ok": ok}


def release_lockdown(source: str) -> dict:
    """释放某来源；最后一个释放时撤销。"""
    with _lock:
        _sources.discard(source)
        if _sources:
            return {"ok": True, "still_active": True}
        _set_ifeo(False)
        _set_policies(False)
        _write_marker(False)
        logger.info("无障碍逃逸锁定已解除 (source=%s)", source)
        return {"ok": True}


def revert_on_startup() -> None:
    """fail-open：启动时若发现残留标志（上次崩溃/强杀未撤销）→ 无条件撤销 IFEO，
    保证无障碍不会被永久禁用。受管状态若仍有效，服务器重连会重新下发、再次锁定。"""
    try:
        if winreg is not None and _MARKER.exists():
            _set_ifeo(False)
            _set_policies(False)
            _write_marker(False)
            logger.info("fail-open：启动时清除了残留的无障碍逃逸锁定")
    except Exception:
        logger.exception("revert_on_startup 失败")
