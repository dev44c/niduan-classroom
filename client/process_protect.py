"""
进程自保护模块 - 防止学生通过任务管理器终止客户端进程。

原理：通过 Windows API 修改当前进程的 DACL（自由访问控制列表），
对所有非管理员用户拒绝 PROCESS_TERMINATE 权限。

效果：
- 普通用户在任务管理器中点击"结束任务"会被拒绝（"拒绝访问"）
- 管理员仍然可以终止进程
- 以 SYSTEM 身份运行的服务不受影响
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import logging
import os

log = logging.getLogger("client.process_protect")

# --- Windows 常量 ---
PROCESS_TERMINATE = 0x0001
PROCESS_SUSPEND_RESUME = 0x0800
WRITE_DAC = 0x00040000
READ_CONTROL = 0x00020000
DACL_SECURITY_INFORMATION = 0x00000004

ACL_REVISION = 2
ACCESS_DENIED_ACE_TYPE = 0x01

# Well-known SID: S-1-1-0 (Everyone)
EVERYONE_SID = b"\x01\x01\x00\x00\x00\x00\x00\x01\x00\x00\x00\x00"

# --- 结构体定义 ---
class ACL(ctypes.Structure):
    _fields_ = [
        ("AclRevision", ctypes.c_byte),
        ("Sbz1", ctypes.c_byte),
        ("AclSize", ctypes.c_ushort),
        ("AceCount", ctypes.c_ushort),
        ("Sbz2", ctypes.c_ushort),
    ]

class ACE_HEADER(ctypes.Structure):
    _fields_ = [
        ("AceType", ctypes.c_byte),
        ("AceFlags", ctypes.c_byte),
        ("AceSize", ctypes.c_ushort),
    ]

class ACCESS_DENIED_ACE(ctypes.Structure):
    _fields_ = [
        ("Header", ACE_HEADER),
        ("Mask", wintypes.DWORD),
        ("SidStart", wintypes.DWORD),
    ]

# --- API 声明 ---
advapi32 = ctypes.windll.advapi32
kernel32 = ctypes.windll.kernel32

GetCurrentProcess = kernel32.GetCurrentProcess
GetCurrentProcess.restype = wintypes.HANDLE

OpenProcessToken = advapi32.OpenProcessToken
OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
OpenProcessToken.restype = wintypes.BOOL


def _create_everyone_sid() -> ctypes.Array:
    """创建 Everyone (S-1-1-0) SID"""
    SID_SIZE = 12
    sid = (ctypes.c_byte * SID_SIZE)()
    ctypes.memmove(sid, EVERYONE_SID, SID_SIZE)
    return sid


def protect_current_process() -> bool:
    """
    修改当前进程 DACL，拒绝 Everyone 的 PROCESS_TERMINATE 权限。

    返回 True 表示保护成功，False 表示失败（例如权限不足）。
    """
    try:
        # 获取当前进程句柄（带 WRITE_DAC 权限）
        hProcess = kernel32.OpenProcess(
            WRITE_DAC | READ_CONTROL,
            False,
            os.getpid(),
        )
        if not hProcess:
            log.warning("process_protect: OpenProcess failed, err=%d", kernel32.GetLastError())
            return False

        try:
            return _apply_deny_terminate(hProcess)
        finally:
            kernel32.CloseHandle(hProcess)

    except Exception:
        log.exception("process_protect: unexpected error")
        return False


def _apply_deny_terminate(hProcess: int) -> bool:
    """通过 SetKernelObjectSecurity 给进程加一条 Deny PROCESS_TERMINATE ACE"""

    # 先获取当前 DACL
    sd_size = wintypes.DWORD(0)
    advapi32.GetKernelObjectSecurity(
        hProcess, DACL_SECURITY_INFORMATION, None, 0, ctypes.byref(sd_size)
    )
    if sd_size.value == 0:
        log.warning("process_protect: GetKernelObjectSecurity size query failed")
        return False

    sd_buf = (ctypes.c_byte * sd_size.value)()
    if not advapi32.GetKernelObjectSecurity(
        hProcess, DACL_SECURITY_INFORMATION, sd_buf, sd_size, ctypes.byref(sd_size)
    ):
        log.warning("process_protect: GetKernelObjectSecurity failed")
        return False

    # 获取现有 DACL
    dacl_ptr = ctypes.POINTER(ACL)()
    dacl_present = wintypes.BOOL(False)
    dacl_defaulted = wintypes.BOOL(False)
    if not advapi32.GetSecurityDescriptorDacl(
        sd_buf, ctypes.byref(dacl_present), ctypes.byref(dacl_ptr), ctypes.byref(dacl_defaulted)
    ):
        log.warning("process_protect: GetSecurityDescriptorDacl failed")
        return False

    # 计算新 ACL 大小
    everyone_sid = _create_everyone_sid()
    sid_size = len(everyone_sid)
    # ACE 大小 = ACE_HEADER(4) + Mask(4) + SID
    ace_size = ctypes.sizeof(ACE_HEADER) + 4 + sid_size

    old_acl_size = dacl_ptr.contents.AclSize if dacl_present.value and dacl_ptr else 0
    new_acl_size = max(old_acl_size, ctypes.sizeof(ACL)) + ace_size
    # 对齐到 4 字节
    new_acl_size = (new_acl_size + 3) & ~3

    new_acl_buf = (ctypes.c_byte * new_acl_size)()

    if not advapi32.InitializeAcl(new_acl_buf, new_acl_size, ACL_REVISION):
        log.warning("process_protect: InitializeAcl failed, err=%d", kernel32.GetLastError())
        return False

    # 先添加 Deny ACE（Deny ACE 应在 Allow ACE 之前）
    deny_mask = PROCESS_TERMINATE | PROCESS_SUSPEND_RESUME
    if not advapi32.AddAccessDeniedAce(
        new_acl_buf, ACL_REVISION, deny_mask, everyone_sid
    ):
        log.warning("process_protect: AddAccessDeniedAce failed, err=%d", kernel32.GetLastError())
        return False

    # 复制原有 ACE
    if dacl_present.value and dacl_ptr:
        old_acl = dacl_ptr.contents
        for i in range(old_acl.AceCount):
            ace_ptr = ctypes.c_void_p()
            if advapi32.GetAce(dacl_ptr, i, ctypes.byref(ace_ptr)):
                ace_header = ctypes.cast(ace_ptr, ctypes.POINTER(ACE_HEADER)).contents
                advapi32.AddAce(
                    new_acl_buf, ACL_REVISION, 0xFFFFFFFF,
                    ace_ptr, ace_header.AceSize
                )

    # 创建新的安全描述符
    new_sd_size = 20 + new_acl_size  # SECURITY_DESCRIPTOR_RELATIVE 最小20字节
    new_sd = (ctypes.c_byte * max(new_sd_size, 40))()

    if not advapi32.InitializeSecurityDescriptor(new_sd, 1):  # SECURITY_DESCRIPTOR_REVISION=1
        log.warning("process_protect: InitializeSecurityDescriptor failed")
        return False

    if not advapi32.SetSecurityDescriptorDacl(new_sd, True, new_acl_buf, False):
        log.warning("process_protect: SetSecurityDescriptorDacl failed")
        return False

    # 应用到进程
    if not advapi32.SetKernelObjectSecurity(hProcess, DACL_SECURITY_INFORMATION, new_sd):
        err = kernel32.GetLastError()
        log.warning("process_protect: SetKernelObjectSecurity failed, err=%d", err)
        return False

    log.info("process_protect: 进程保护已启用，普通用户无法终止本进程")
    return True


def hide_from_tasklist() -> bool:
    """
    尝试隐藏进程窗口（减少在任务栏的可见性）。
    注意：无法真正从任务管理器进程列表中隐藏，但可以隐藏控制台窗口。
    """
    try:
        hwnd = kernel32.GetConsoleWindow()
        if hwnd:
            ctypes.windll.user32.ShowWindow(hwnd, 0)  # SW_HIDE
            log.info("process_protect: 控制台窗口已隐藏")
            return True
    except Exception:
        log.exception("process_protect: hide console failed")
    return False
