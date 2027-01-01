"""客户端 tkinter 窗口的通用 UI helper:统一图标 + ttk 主题。

公开 API:

- ``apply_window_icon(win, name)`` — 给 Tk root 或 Toplevel 设置图标。
  ``name`` 是 ``client/assets/icons/<name>.ico`` 的短名(如 ``"broadcast"``);
  未找到会回退到 ``app.ico``,再不行就静默放过(默认羽毛笔)。
- ``apply_theme(root)`` — 若 ``sv_ttk`` 可用,套上 Sun Valley 主题,让 ttk.* 控件 Win11 风;
  对裸 tk.* 控件无影响,不破坏现有窗口配色。

定位资源策略:
    icon 资源在源码同级的 ``assets/icons/`` 下。Python 启动时 ``__file__`` 始终指向
    安装目录中真实路径,PyArmor 混淆后这条路径仍然有效。
"""
from __future__ import annotations

import logging
import math
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional, Tuple

_logger = logging.getLogger(__name__)

_ICON_DIR = Path(__file__).resolve().parent / "assets" / "icons"


def install_quiet_tk_exceptions(root) -> None:
    """给 Tk root 装过滤版 ``report_callback_exception``:吞掉"回调触发时窗口已销毁"
    的良性竞态(``TclError: bad window path name`` —— customtkinter 给 Toplevel 排的
    延时 ``focus()``/``lift()`` 在窗口销毁后才触发,最常见),其余异常照常打印
    traceback(不掩盖真错)。tkinter 的回调异常统一走 **root** 的该方法,装在 root
    上即覆盖其下所有 Toplevel。
    """
    def _handler(exc, val, tb):
        try:
            import _tkinter
            if isinstance(val, _tkinter.TclError) and "bad window path name" in str(val):
                _logger.debug("stale Tk callback ignored: %s", val)
                return
        except Exception:
            pass
        import traceback as _tb
        _tb.print_exception(exc, val, tb)

    try:
        root.report_callback_exception = _handler
    except Exception:
        _logger.debug("install_quiet_tk_exceptions failed", exc_info=True)


_ctk_import_lock = threading.RLock()


def _import_customtkinter_locked():
    """在进程级锁内做一次完整的 top-level ``import customtkinter``,返回模块或 None。

    customtkinter 有循环 import:``customtkinter/__init__`` **最后一步**才把 ``windows``
    子包的 ``CTk`` 绑定好,而 ``ctk_base_class`` 早就 ``from .... import windows`` 并在
    建控件时读 ``windows.CTk``。当两个线程**同时首次** import(一个走 top-level、一个
    走 ``disable_ctk_background_loops`` 的深层子模块 import),Python 的死锁规避可能把
    "尚未绑定 CTk"的半初始化 windows 模块交给其中一方 → 建控件时炸
    ``AttributeError: module 'customtkinter.windows' has no attribute 'CTk'``,
    直接打死窗口线程(屏幕广播接收窗 / “屏幕正在共享” toast 都栽过)。

    对策:所有首次 import 路径都经此锁串行 —— 谁先拿到锁谁把 ``__init__`` 完整跑完
    (含绑定 ``windows.CTk``),其余线程等锁,随后拿到的都是已缓存的**完整**模块。
    用 RLock:``ensure_ctk_background_loops_disabled`` 持锁 → ``disable_…`` → 本函数,
    同线程可重入,不自锁。锁内只做纯 import(不碰 Tcl / 不建控件),不会与"每窗口一
    Tk 解释器"的跨线程死锁史相冲突。
    """
    with _ctk_import_lock:
        try:
            import customtkinter as ctk  # type: ignore  # 完整 __init__ 绑定 windows.CTk
            return ctk
        except Exception as exc:
            _logger.debug("customtkinter import failed: %s", exc)
            return None


def disable_ctk_background_loops() -> None:
    """关停 customtkinter 两个进程级后台轮询循环——防止跨线程 Tcl 调用拖垮客户端。

    customtkinter 的 ``ScalingTracker.check_dpi_scaling``（100ms，检测 DPI 变化）
    和 ``AppearanceModeTracker.update``（30ms，检测系统明暗主题）都是**进程级单
    循环**：每次 tick 会遍历**所有线程**里注册过的 CTk 窗口，对别的线程拥有的
    窗口直接调用 ``winfo_exists()`` / ``after()`` —— 跨 Tcl 解释器调用。

    本客户端每个窗口在各自独立线程里跑自己的 ``tk.Tk()``。一旦某次轮询命中
    一个正处于创建 / 销毁中的窗口（那一刻它的线程没在跑事件循环），这个跨线程
    Tcl 调用就会**永久阻塞**，把发起轮询的线程一起拖死——典型表现就是
    "重新签到后打开积分商城，整个客户端卡死"（签到弹窗与商城窗口都是 CTk 窗口，
    一个在销毁、一个在创建，正好被轮询撞上）。

    处理：在任何 CTk 控件创建之前，把两个 ``update_loop_running`` 置 True——于是
    ``ScalingTracker.add_widget`` / ``AppearanceModeTracker.add`` 里的
    ``if not update_loop_running`` 恒为假，轮询循环永不启动；并把循环方法本身
    替换成空操作以防万一（例如已被提前调度）。

    代价：窗口拖到不同 DPI 的显示器不会自动重新缩放、操作系统明暗主题运行时
    切换不自动跟随。本客户端固定深色主题、窗口不跨屏拖动，无实际影响。

    幂等：可安全重复调用。实际触发时机见 ``ensure_ctk_background_loops_disabled()``——
    由 ``apply_window_icon`` 在首次建窗时调用一次，而不是模块 import 时。
    """
    # 先在锁内完成整包 import(绑定 windows.CTk)再碰深层子模块 —— 深层子模块 import
    # 与并发 top-level import 竞争,正是"半初始化 windows"的来源。见
    # _import_customtkinter_locked。
    _import_customtkinter_locked()
    try:
        from customtkinter.windows.widgets.scaling.scaling_tracker import (
            ScalingTracker,
        )
        ScalingTracker.update_loop_running = True
        ScalingTracker.check_dpi_scaling = classmethod(lambda cls: None)
    except Exception as exc:  # customtkinter 缺失 / 版本结构变化 —— 静默放过
        _logger.debug("disable ScalingTracker loop failed: %s", exc)
    try:
        from customtkinter.windows.widgets.appearance_mode.appearance_mode_tracker import (  # noqa: E501
            AppearanceModeTracker,
        )
        AppearanceModeTracker.update_loop_running = True
        AppearanceModeTracker.update = classmethod(lambda cls: None)
    except Exception as exc:
        _logger.debug("disable AppearanceModeTracker loop failed: %s", exc)


_ctk_loops_disabled = False


def ensure_ctk_background_loops_disabled() -> None:
    """幂等触发一次 ``disable_ctk_background_loops()``。

    由 ``apply_window_icon`` 在建窗时调用——保证"第一个 CTk 控件创建前"这一
    不变式仍然成立,同时把 customtkinter 的 import 推迟到真正建窗的那一刻,
    而不是"任何模块 import ui_utils"的那一刻(后者会让每个只是
    ``from .ui_utils import apply_window_icon`` 的 GUI 模块在 import 时就
    拉入 customtkinter + PIL,拖慢客户端启动)。
    """
    global _ctk_loops_disabled
    if _ctk_loops_disabled:
        return
    # 双检锁:把"首次 import + 打补丁"串行化 —— 并发首次 import 正是撞出半初始化
    # customtkinter 的根因(见 _import_customtkinter_locked)。flag 在锁内、
    # disable_…() 之后才置位,故"读到 True ⟹ 补丁已就位"的不变式依旧成立;有过多
    # Tk 跨线程死锁史,这点串行保险值得。
    with _ctk_import_lock:
        if _ctk_loops_disabled:
            return
        disable_ctk_background_loops()
        _ctk_loops_disabled = True


def load_ready_customtkinter(wait_s: float = 0.5):
    """Return customtkinter only if it is *fully* initialized, else None.

    customtkinter has a circular import: ``customtkinter/__init__`` binds the
    ``windows`` subpackage's ``CTk`` as its LAST step, while ``ctk_base_class``
    (imported far earlier) references ``windows.CTk`` at widget-creation time in
    ``_detect_color_of_master``. When the very first import races across threads,
    some deployed runtimes leave the module partially initialized, and creating a
    CTk widget then raises
    ``AttributeError: module 'customtkinter.windows' has no attribute 'CTk'`` —
    which, in code that only guards ``ImportError``, escapes and kills the window
    thread (e.g. the screen-broadcast display thread died so received video never
    rendered; the "屏幕正在共享" toast silently failed).

    So confirm ``customtkinter.windows.CTk`` is bound before any CTk widget is
    created. Briefly poll in case a concurrent first-import is still finishing;
    on give-up return None so the caller falls back to a plain-tk window.

    The import goes through the serialized ``_import_customtkinter_locked`` (so a
    concurrent first-import cannot expose the partial module) and is done lazily
    inside the call (never at module import) to preserve the lazy-import budget.
    """
    import time
    ctk = _import_customtkinter_locked()
    if ctk is None:
        return None
    steps = max(1, int(wait_s / 0.05))
    for i in range(steps + 1):
        win = getattr(ctk, "windows", None)
        if win is not None and hasattr(win, "CTk"):
            return ctk
        if i < steps:
            time.sleep(0.05)
    _logger.warning("customtkinter partially initialized (windows.CTk missing)")
    return None


# ── 多 Tk 解释器（每窗口一线程）安全补丁 ──────────────────────────────────
#
# 本客户端每个窗口在独立线程跑自己的 tk.Tk()。_tkinter 对"跨线程调用别的解释
# 器"的处理是：目标线程在 mainloop 里 → 排队等它处理（无限等）；不在 → 轮询
# 1 秒后抛 RuntimeError("main thread is not in main loop")。由此带来三类线上
# 事故（2026-06 积分商城/聊天窗口随机卡顿闪退）：
#
# 1. 卡顿：CTkFont / sv_ttk / 裸 StringVar / 裸 PhotoImage 默认绑到进程级
#    tkinter._default_root（别的线程的解释器）→ 建窗口时几十次跨线程往返；
#    窗口销毁后残留的 PhotoImage 被任意线程的 GC 回收时,每张先卡整 1 秒再抛
#    RuntimeError（日志里 "Exception ignored in Image.__del__" 噪音）。
# 2. 假死：工具栏线程调 show_xxx 往商城解释器 marshal、商城线程建字体往
#    _default_root marshal —— 两个都在 mainloop 里互等 → AB-BA 死锁。GUI 全
#    冻结但进程活着,watchdog（按进程存活判断）不会拉起。
# 3. 闪退：死窗口的 tkapp（解释器句柄）最后一个引用在**别的线程**被 GC 释放
#    → Tcl_DeleteInterp 在错误线程执行 → Tcl panic
#    "Tcl_AsyncDelete: async handler deleted by the wrong thread" → abort()
#    整进程退出,无任何 Python traceback。
#
# 对策（全部进程级、幂等、import 即生效）：
# a) register_thread_root(root)：把 root 登记为**当前线程**的默认根,并 patch
#    tkinter._get_default_root 优先返回本线程的根 → 字体/主题/变量/图片都绑
#    到窗口自己的解释器,跨线程调用从源头消失。apply_window_icon 对 tk.Tk
#    根自动登记（全部窗口骨架都会调它）。
# b) 根销毁时（<Destroy> 钩子,在 owner 线程触发）把它的 tkapp 记入"死亡注册
#    表"并**强引用保活**：tkapp 永不被 GC 释放 → 永远不会发生跨线程
#    Tcl_DeleteInterp panic。代价是每个关闭的窗口泄漏一个解释器骨架（几十
#    KB 量级,客户端按天重启,可接受）。
# c) tkinter.Image / Variable / font.Font 的 __del__ 包一层：tkapp 已在死亡
#    注册表 → 直接跳过（解释器整体已废,无需逐个删）；其余情况照旧,但吞掉
#    跨线程 RuntimeError（仅噪音）。消掉"每张图卡 1 秒"。

_thread_root_local = threading.local()
# 已销毁根的 tkapp 强引用。刻意不设上限：从这里逐出 = 在不确定的线程释放
# tkapp = 重新引入 Tcl_AsyncDelete panic。
_dead_tkapps: list = []
_dead_tkapp_ids: set = set()
_dead_lock = threading.Lock()


def _mark_tkapp_dead(tkapp) -> None:
    if tkapp is None:
        return
    with _dead_lock:
        if id(tkapp) not in _dead_tkapp_ids:
            _dead_tkapps.append(tkapp)       # 强引用保活，防跨线程 dealloc
            _dead_tkapp_ids.add(id(tkapp))
            # 额外手动 +1 引用计数使其**永生**：解释器关闭(finalization)时模块
            # 字典被清空、上面的强引用消失,若 tkapp 在主线程被 dealloc,
            # Tcl_DeleteInterp 仍会在错误线程触发 Tcl_AsyncDelete panic →
            # abort()。永生化后该对象永不 dealloc,由进程退出统一回收。
            try:
                import ctypes
                ctypes.pythonapi.Py_IncRef(ctypes.py_object(tkapp))
            except Exception as exc:
                _logger.debug("immortalize dead tkapp failed: %s", exc)


def _is_tkapp_dead(tkapp) -> bool:
    return tkapp is not None and id(tkapp) in _dead_tkapp_ids


def register_thread_root(root) -> None:
    """把 ``root`` 登记为当前线程的默认 Tk 根。幂等，失败静默。

    每个"线程内自建 tk.Tk()" 的窗口都应在创建根后立刻调用（apply_window_icon
    已自动代劳）。效果：本线程内不传 master 的 Font/StringVar/PhotoImage/
    ttk.Style 全部绑定到本线程的解释器，不再跨线程。
    """
    if root is None:
        return
    try:
        _thread_root_local.root = root

        def _on_destroy(event, _root=root):
            if getattr(event, "widget", None) is not _root:
                return
            _mark_tkapp_dead(getattr(_root, "tk", None))
            if getattr(_thread_root_local, "root", None) is _root:
                _thread_root_local.root = None

        root.bind("<Destroy>", _on_destroy, add="+")
    except Exception as exc:
        _logger.debug("register_thread_root failed: %s", exc)


def _install_thread_safety_patches() -> None:
    """patch tkinter：thread-local 默认根 + 死解释器 __del__ 守卫。幂等。"""
    import tkinter

    if getattr(tkinter, "_classroom_thread_safety", False):
        return
    tkinter._classroom_thread_safety = True

    _orig_get_default_root = tkinter._get_default_root

    def _patched_get_default_root(what=None):
        r = getattr(_thread_root_local, "root", None)
        if r is not None:
            try:
                if r.winfo_exists():
                    return r
            except Exception:
                pass
            _thread_root_local.root = None
        return _orig_get_default_root(what)

    tkinter._get_default_root = _patched_get_default_root

    def _wrap_del(cls, tkapp_attr: str) -> None:
        orig_del = cls.__del__

        def _safe_del(self):
            if _is_tkapp_dead(getattr(self, tkapp_attr, None)):
                return                      # 解释器已整体作废，无需逐个删
            try:
                orig_del(self)
            except RuntimeError:
                pass                        # 跨线程 + 目标不在 mainloop —— 仅噪音

        cls.__del__ = _safe_del

    try:
        _wrap_del(tkinter.Image, "tk")
    except Exception as exc:
        _logger.debug("wrap Image.__del__ failed: %s", exc)
    try:
        _wrap_del(tkinter.Variable, "_tk")
    except Exception as exc:
        _logger.debug("wrap Variable.__del__ failed: %s", exc)
    try:
        import tkinter.font as _tkfont
        _wrap_del(_tkfont.Font, "_tk")
    except Exception as exc:
        _logger.debug("wrap Font.__del__ failed: %s", exc)


try:
    _install_thread_safety_patches()
except Exception as _exc:  # tkinter 不可用等极端情况——客户端无 GUI 也能继续跑
    _logger.debug("install thread safety patches failed: %s", _exc)

# PhotoImage 必须 per-window 持有(跨 tk.Tk interpreter 共享 PhotoImage 会触发
# TclError "image doesn't exist") — 缓存挂到 win 自己上,见下方实现。


# ── UIAccess 进程下 Tk 内容窗口脱离外框 ──────────────────────────────────
#
# watchdog 以 TokenUIAccess 拉起主客户端(input_lock 的 RegisterPointerInputTarget
# 需要)。UIAccess 进程里,Windows 拒绝把"非置顶"窗口 SetParent 到"置顶"窗口下。
# Tk 顶层窗口的内容 HWND(TkChild)先作为桌面子窗口创建,首次映射时才 SetParent
# 进外框;若外框已带 -topmost,这一步失败 → 内容窗口留在桌面 (0,0) 单独显示,
# 置顶外框空着。线上现象:学生工具栏跑到屏幕左上角、进任务栏、悬停无效。
# 修复:检测内容窗口的父窗口不是外框时,临时去掉外框置顶 → SetParent → 恢复置顶。

_parenting_u32 = None


def _parenting_user32():
    global _parenting_u32
    if _parenting_u32 is not None:
        return _parenting_u32
    import ctypes
    from ctypes import wintypes
    u = ctypes.WinDLL("user32", use_last_error=True)   # 私有实例,不改共享 argtypes
    u.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    u.GetAncestor.restype = wintypes.HWND
    u.SetParent.argtypes = [wintypes.HWND, wintypes.HWND]
    u.SetParent.restype = wintypes.HWND
    get_long = getattr(u, "GetWindowLongPtrW", None) or u.GetWindowLongW
    get_long.argtypes = [wintypes.HWND, ctypes.c_int]
    get_long.restype = ctypes.c_ssize_t
    u.SetWindowPos.argtypes = [wintypes.HWND, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                               ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    u.SetWindowPos.restype = wintypes.BOOL
    u.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    u.GetClientRect.restype = wintypes.BOOL
    u.MoveWindow.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                             ctypes.c_int, wintypes.BOOL]
    u.MoveWindow.restype = wintypes.BOOL
    u._classroom_get_long = get_long
    _parenting_u32 = u
    return u


def ensure_toplevel_parented(win: Any) -> bool:
    """内容窗口脱离外框时重新挂回。返回是否执行了修复。须在 win 的 Tk 线程调用。"""
    if sys.platform != "win32" or win is None:
        return False
    try:
        child = int(win.winfo_id())
        wrapper = int(win.wm_frame(), 16)
    except Exception:
        return False                       # 窗口已销毁 / 尚未创建外框
    if not child or not wrapper or child == wrapper:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        u = _parenting_user32()
        if int(u.GetAncestor(child, 1) or 0) == wrapper:   # GA_PARENT
            return False
        flags = 0x0001 | 0x0002 | 0x0010   # SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE
        topmost = bool(int(u._classroom_get_long(wrapper, -20)) & 0x00000008)
        if topmost:
            u.SetWindowPos(wrapper, ctypes.c_void_p(-2), 0, 0, 0, 0, flags)   # NOTOPMOST
        err = 0
        try:
            ctypes.set_last_error(0)
            if u.SetParent(child, wrapper):
                rc = wintypes.RECT()
                if u.GetClientRect(wrapper, ctypes.byref(rc)):
                    u.MoveWindow(child, 0, 0, rc.right - rc.left, rc.bottom - rc.top, True)
            else:
                err = ctypes.get_last_error()
        finally:
            if topmost:
                u.SetWindowPos(wrapper, ctypes.c_void_p(-1), 0, 0, 0, 0, flags)  # TOPMOST
        if int(u.GetAncestor(child, 1) or 0) == wrapper:
            _logger.warning("reattached detached Tk content window: child=%#x wrapper=%#x topmost=%s",
                            child, wrapper, topmost)
            return True
        _logger.error("reattach Tk content window failed: child=%#x wrapper=%#x topmost=%s err=%d",
                      child, wrapper, topmost, err)
    except Exception as exc:
        _logger.error("ensure_toplevel_parented failed: %s", exc, exc_info=True)
    return False


def watch_toplevel_parenting(win: Any) -> None:
    """窗口每次映射后(空闲时)校验一次内容窗口是否挂在外框上。幂等。"""
    if sys.platform != "win32" or win is None or getattr(win, "_classroom_parent_watch", False):
        return
    try:
        win._classroom_parent_watch = True

        def _on_map(event, _win=win):
            if getattr(event, "widget", None) is not _win:
                return                     # 子控件的 <Map> 也会冒泡到顶层绑定
            try:
                _win.after_idle(lambda: ensure_toplevel_parented(_win))
            except Exception as exc:
                _logger.debug("schedule parenting check failed: %s", exc)

        win.bind("<Map>", _on_map, add="+")
    except Exception as exc:
        _logger.debug("watch_toplevel_parenting failed: %s", exc)


def _is_ctk(win: Any) -> bool:
    """判断 win 是否是 customtkinter.CTk 实例(避免给它套 sv_ttk)。"""
    try:
        import customtkinter  # type: ignore
        return isinstance(win, customtkinter.CTk)
    except ImportError:
        return False
    except Exception:
        return False


def _icon_path(name: str, ext: str) -> Optional[Path]:
    from .branding import brand_icon_path
    branded = brand_icon_path(name, ext)
    if branded is not None:
        return branded
    p = _ICON_DIR / f"{name}.{ext}"
    if p.is_file():
        return p
    # 回退到通用图标
    if name != "app":
        fb = _ICON_DIR / f"app.{ext}"
        if fb.is_file():
            return fb
    return None


def apply_window_icon(win: Any, name: str = "app") -> None:
    """给 tkinter 窗口设置图标 + 顺手套 sv_ttk 主题。失败静默——绝不阻塞 UI 启动。

    在 Windows 上同时设 ``iconbitmap`` (任务栏 + 标题栏小图标) 与
    ``iconphoto`` (Alt+Tab 大图标),最大化覆盖率。

    **重要**:绝对不使用 ``default=True`` / ``iconphoto(True, ...)`` 形式。Tk 把
    ``-default`` 写到进程级的窗口类上,一个进程开多个 ``tk.Tk()`` 时,后开窗口
    设了 default 会"穿透"覆盖掉之前所有窗口的图标——表现就是"窗口多了后都变成同一个"。
    每个窗口只设自身的 per-window icon,不污染全局。

    当 ``win`` 是 ``tk.Tk`` 根窗口时,尝试套 Sun Valley 主题——sv_ttk 没装则跳过。
    """
    if win is None:
        return
    ensure_ctk_background_loops_disabled()   # 建窗时才触发,早于首个 CTk 控件
    # tk.Tk 根（含 CTk，它是 tk.Tk 子类）→ 自动登记为本线程默认根。必须在
    # sv_ttk / 字体等任何"不传 master"的操作之前做，否则它们会绑到别的线程
    # 的解释器（见上方线程安全补丁注释）。
    try:
        import tkinter as _tk
        if isinstance(win, _tk.Tk):
            register_thread_root(win)
        if isinstance(win, (_tk.Tk, _tk.Toplevel)):
            watch_toplevel_parenting(win)
            from .ime_diagnostics import install_ime_diagnostics
            install_ime_diagnostics(win, name)
    except Exception:
        pass
    try:
        ico = _icon_path(name, "ico")
        if ico is not None:
            try:
                win.iconbitmap(str(ico))
            except Exception as exc:
                _logger.debug("iconbitmap %s failed: %s", name, exc)

        png = _icon_path(name, "png")
        if png is not None:
            try:
                import tkinter as tk
                key = str(png)
                # 每个窗口缓存自己的 PhotoImage —— PhotoImage 跨 interpreter 不安全,
                # 不能全局缓存(否则 master 失效会触发 _tkinter.TclError)
                cache_attr = "_classroom_icon_photo"
                photo = getattr(win, cache_attr, None)
                if photo is None:
                    photo = tk.PhotoImage(file=key, master=win)
                    try:
                        setattr(win, cache_attr, photo)
                    except Exception:
                        pass
                # default=False:只对本窗口生效,不污染其他 tk.Tk 实例
                win.wm_iconphoto(False, photo)
            except Exception as exc:
                _logger.debug("iconphoto %s failed: %s", name, exc)

        # 顺便把 Sun Valley 主题套上(仅对纯 tk.Tk 根窗口生效)
        # 跳过 customtkinter.CTk —— ctk 自带一整套 dark/light/blue 主题,
        # 再套 sv_ttk 反而会污染 ttk 子控件的样式
        try:
            import tkinter as tk
            if isinstance(win, tk.Tk) and not _is_ctk(win):
                apply_theme(win)
        except Exception:
            pass

        # DWM 深色标题栏:客户端全窗口固定深色主题,白标题栏最出戏。
        # best-effort,旧系统 / 无边框窗口静默跳过;不刷新事件队列。
        # 外框尚未创建时在首次 Map 设置,不会提前显示尚未构建完成的窗口。
        # 能读到 hex 背景色时一并传 caption_color,标题栏与内容完全融合
        # (CTk 窗口构造时已把 fg_color 写入 tk bg;纯 tk 根默认 SystemButtonFace
        # 不是 hex → 跳过,只套深色模式)。Win11 才支持 caption 配色,旧系统忽略。
        try:
            from .ui_theme import apply_dark_titlebar
            caption = None
            try:
                bg = str(win.cget("background"))
                if len(bg) == 7 and bg.startswith("#"):
                    int(bg[1:], 16)  # 非法 hex 会抛 ValueError → 跳过
                    caption = bg
            except Exception as exc2:
                _logger.debug("read window bg for caption failed: %s", exc2)
            apply_dark_titlebar(win, caption_color=caption)
        except Exception as exc:
            _logger.debug("apply_dark_titlebar via icon hook failed: %s", exc)
    except Exception as exc:
        _logger.debug("apply_window_icon(%s) unexpected error: %s", name, exc)


def prepare_window_hidden(win: Any) -> None:
    """Opt this window into explicit hidden construction and ready presentation.

    Use immediately after constructing the visible window, before icons,
    resizable(), or widgets. CTk's withdraw() also cancels any pending titlebar
    state restoration from its constructor. Never change the CTk class flags:
    legacy windows still rely on the constructor's own withdraw behavior.
    """
    win.withdraw()
    win._classroom_hidden_build_started = time.perf_counter()
    if sys.platform == "win32" and hasattr(win, "_deactivate_windows_window_header_manipulation"):
        win._deactivate_windows_window_header_manipulation = True


def show_window_ready(win: Any, *, maximize: bool = False) -> None:
    """Present a fully built, withdrawn window from its owning UI thread.

    Callers must use prepare_window_hidden immediately after construction, then
    build widgets and set geometry before calling this function. Do not deiconify before
    requesting zoomed: that exposes the normal-sized window for one frame.
    """
    layout_started = time.perf_counter()
    build_started = getattr(win, "_classroom_hidden_build_started", None)
    win.update_idletasks()
    layout_ms = (time.perf_counter() - layout_started) * 1000
    # Keep timings separate: hidden construction may include slow local assets,
    # while this flush measures the cost of resolving the first-frame layout.
    # Log on the event loop so logging I/O cannot hold up presentation itself.
    if build_started is not None:
        win._classroom_hidden_build_started = None
        build_ms = (layout_started - build_started) * 1000
        try:
            title = win.title()
            win.after(0, lambda: _logger.info(
                "window_ready title=%r build_ms=%.1f layout_ms=%.1f",
                title, build_ms, layout_ms))
        except Exception:
            pass
    if maximize:
        try:
            win.state("zoomed")
            return
        except Exception:
            try:
                win.attributes("-zoomed", True)
            except Exception:
                pass
    win.deiconify()


def apply_theme(root: Any, theme: str = "light") -> None:
    """套 Sun Valley ttk 主题。无 sv_ttk 或调用失败时静默。

    注意:只影响 ttk.* 控件;客户端大多数窗口用裸 tk.* + 手绘配色,这层对它们无效——
    保留是为了将来局部改造 ttk 时不用重新到处插主题代码。
    """
    if root is None:
        return
    try:
        import sv_ttk  # type: ignore
    except ImportError:
        return
    try:
        sv_ttk.set_theme(theme)
    except Exception as exc:
        _logger.debug("sv_ttk.set_theme(%s) failed: %s", theme, exc)


def flow_layout(container: Any, *, h_gap: int = 6, v_gap: int = 4,
                fallback_width: int = 700) -> None:
    """把 ``container`` 的直接子控件按实际宽度流式排成多行（grid），并随
    容器宽度变化自动重排——按钮/chip 多时按窗口尺寸换行，不再被单行
    ``pack(side="left")`` 挤出可视区。

    用法：先把所有子控件**创建但不 pack/grid**到 container 里，然后调用
    ``flow_layout(container)`` 一次即可。之后窗口被拉宽/缩窄时自动 reflow。
    重复调用安全（重新收集子控件并重排；<Configure> 只绑一次，回调指向
    最新一轮 reflow）。

    实现注意：
    - 宽度全部用物理像素（``winfo_reqwidth`` / ``winfo_width`` 一致），与
      customtkinter 的 DPI 缩放天然兼容（见 CLAUDE.md 的 DPI 双重缩放陷阱——
      这里不经过 ``geometry()``，无该问题）。
    - <Configure> 用 ``add="+"`` 追加绑定，不能覆盖 CTk 控件自身的重绘绑定。
    - 重排有 80ms 防抖：连续拖拽缩放只在停下后排一次，避免逐像素重排闪烁。
    """
    state = {"last_w": 0, "job": None}

    def _reflow() -> None:
        state["job"] = None
        try:
            if not container.winfo_exists():
                return
            avail = int(container.winfo_width())
        except Exception:
            return
        if avail <= 60:                      # 尚未完成首次布局 → 用回落宽
            avail = fallback_width
        # CTkFrame 的内部画布(_canvas/_background_frame)也在 winfo_children
        # 里 —— 它们是背景渲染件(place 管理),绝不能被当成 chip 参与 grid
        internal = set()
        for attr in ("_canvas", "_background_frame"):
            wdg = getattr(container, attr, None)
            if wdg is not None:
                internal.add(str(wdg))
        try:
            children = [w for w in container.winfo_children()
                        if str(w) not in internal and w.winfo_exists()]
        except Exception:
            return
        row = col = 0
        x = 0
        for w in children:
            try:
                cw = int(w.winfo_reqwidth()) + h_gap
                if col > 0 and x + cw > avail:
                    row += 1
                    col = 0
                    x = 0
                w.grid(row=row, column=col, sticky="w",
                       padx=(0, h_gap), pady=(0, v_gap))
                col += 1
                x += cw
            except Exception:
                continue

    def _on_configure(_e=None) -> None:
        try:
            w = int(container.winfo_width())
        except Exception:
            return
        if abs(w - state["last_w"]) <= 2:    # 高度变化/抖动不触发重排
            return
        state["last_w"] = w
        if state["job"] is not None:
            try:
                container.after_cancel(state["job"])
            except Exception:
                pass
            state["job"] = None
        try:
            state["job"] = container.after(80, _reflow)
        except Exception:
            pass

    _reflow()                                # 先按当前/回落宽度排一次
    # 同一容器重复调用（重渲染）时只绑一次 <Configure>，回调始终取最新 _reflow，
    # 避免绑定随重渲染次数累积。注意必须用 tkinter.Misc.bind 直绑容器本体：
    # CTk 控件重写的 bind 会委托给内部 _canvas，而调用方（如宠物面板的
    # food_row）可能已把旧 children 连同内部 canvas 一起 destroy。
    try:
        import tkinter as _tk
        container._flow_on_resize = _on_configure
        if not getattr(container, "_flow_bound", False):
            _tk.Misc.bind(
                container, "<Configure>",
                lambda e: getattr(container, "_flow_on_resize", lambda _: None)(e),
                "+")
            container._flow_bound = True
    except Exception as exc:
        _logger.debug("flow_layout bind <Configure> failed: %s", exc)


# ── 无边框真圆角窗口表面（Win32 -transparentcolor + SDF 抗锯齿内边）──────────
#
# 在无标题栏 (overrideredirect) 弹窗里直接放 CTkFrame(corner_radius=14) 会把
# 圆角外侧的四个三角区域用窗口底色填成实体暗色，视觉上仍是长方形黑角窗口；
# 而仅套 -transparentcolor + CTk 默认 font_shapes 会因为字体抗锯齿把底色
# 混进边框导致彩边/黑边。
#
# 这里用纯标准库 tk.PhotoImage 按精确 SDF 生成对称圆角卡片底图：
# - 圆角外侧（d > r）：精确填充透明色键（Win32 LWA_COLORKEY 彻底抠透，零黑角、
#   零彩边，且兼容 -alpha 淡入淡出动画）；
# - 圆角外缘（d <= r）：纯 border_color，无任何色键渗色；
# - 边框内缘（border_color → bg）：1px SDF 平滑抗锯齿过渡；
# - 内容容器 inner(tk.Frame, bg=bg) 内缩至内圆安全区，保证子控件（含 CTkLabel/
#   CTkButton）抗锯齿只针对 bg 混合，绝不遮盖圆角边框或产生透明破洞。
# 非 Windows 平台或不支持 -transparentcolor 时自动回退为同底色外角，绝不露色键。

_TRANSPARENT_KEY_CANDIDATES: Tuple[str, ...] = (
    "#01fe02",
    "#fe01fe",
    "#0102fe",
    "#02fe01",
)


def _parse_rgb(color: str, widget: Any = None) -> Tuple[int, int, int]:
    """把 #RGB / #RRGGBB 或 Tk 颜色名解析为 8-bit (r, g, b)。"""
    raw = str(color or "").strip()
    if raw.startswith("#"):
        h = raw[1:]
        if len(h) == 3:
            try:
                return (int(h[0] * 2, 16), int(h[1] * 2, 16), int(h[2] * 2, 16))
            except ValueError:
                pass
        elif len(h) == 6:
            try:
                return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
            except ValueError:
                pass
    if widget is not None and raw:
        try:
            r, g, b = widget.winfo_rgb(raw)
            return (r >> 8, g >> 8, b >> 8)
        except Exception:
            pass
    return (26, 34, 52)


def _rgb_hex(rgb: Tuple[int, int, int]) -> str:
    return f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"


def _pick_transparent_key(avoid_rgbs: Tuple[Tuple[int, int, int], ...]) -> str:
    avoid = set(avoid_rgbs)
    for cand in _TRANSPARENT_KEY_CANDIDATES:
        if _parse_rgb(cand) not in avoid:
            return cand
    return _TRANSPARENT_KEY_CANDIDATES[0]


def _compute_rounded_inset(corner_radius_px: int, border_width_px: int) -> int:
    """计算内嵌矩形内容区相对窗口外缘的安全缩进（物理像素）。

    保证内嵌 tk.Frame 的 4 个直角顶点严格落在圆角内填色区内部，
    不遮挡弯曲边框及抗锯齿内沿：
        x = y = r - ri / sqrt(2) = bw + (1 - 1/sqrt(2)) * ri ≈ bw + 0.293 * ri
    向上取整再加 1px 保险余量。
    """
    r = max(0, int(corner_radius_px))
    bw = max(0, int(border_width_px))
    if r <= 0:
        return bw
    ri = max(0, r - bw)
    return max(bw, int(math.ceil(bw + 0.30 * ri)) + 1)


def _build_rounded_corner_rows(
    r: int,
    bw: int,
    bg_rgb: Tuple[int, int, int],
    border_rgb: Tuple[int, int, int],
    outer_rgb: Tuple[int, int, int],
) -> Tuple[list[str], list[str]]:
    """生成左上 / 右上 r×r 圆角像素行（Tcl PhotoImage put 格式）。

    左下、右下由行列表直接反转得到，保证四角严格镜像对称。
    """
    ri = max(0, r - bw)
    bg_hex = _rgb_hex(bg_rgb)
    bd_hex = _rgb_hex(border_rgb)
    outer_hex = _rgb_hex(outer_rgb)
    tl_rows: list[str] = []
    tr_rows: list[str] = []
    for y in range(r):
        dy = r - (y + 0.5)
        row_tl: list[str] = []
        for x in range(r):
            dx = r - (x + 0.5)
            d = math.hypot(dx, dy)
            if d > r:
                col_hex = outer_hex
            elif bw <= 0:
                col_hex = bg_hex
            else:
                t = (ri + 0.5) - d
                if t <= 0.0:
                    col_hex = bd_hex
                elif t >= 1.0:
                    col_hex = bg_hex
                else:
                    rgb = (
                        round(border_rgb[0] * (1.0 - t) + bg_rgb[0] * t),
                        round(border_rgb[1] * (1.0 - t) + bg_rgb[1] * t),
                        round(border_rgb[2] * (1.0 - t) + bg_rgb[2] * t),
                    )
                    if rgb == outer_rgb:
                        rgb = border_rgb
                    col_hex = _rgb_hex(rgb)
            row_tl.append(col_hex)
        tl_rows.append("{" + " ".join(row_tl) + "}")
        tr_rows.append("{" + " ".join(reversed(row_tl)) + "}")
    return tl_rows, tr_rows


class RoundedWindowSurface:
    """无边框弹窗的真圆角卡片容器。

    ``surface.content`` 为内部 ``tk.Frame(bg=bg)``，调用方把所有文本/按钮放进
    ``surface.content`` 即可；窗口外四角在 Windows 上由 ``-transparentcolor``
    完全抠透。
    """

    def __init__(
        self,
        win: Any,
        *,
        bg: str,
        border_color: str = "",
        border_width: int = 2,
        corner_radius: int = 14,
        dpi_scale: Optional[float] = None,
    ) -> None:
        import tkinter as tk

        self.win = win
        if dpi_scale is None:
            try:
                dpi_scale = max(1.0, float(win.winfo_fpixels("1i")) / 96.0)
            except Exception:
                dpi_scale = 1.0
        self.scale: float = max(1.0, float(dpi_scale))

        self._bg_rgb = _parse_rgb(bg, win)
        self._bg_hex = _rgb_hex(self._bg_rgb)
        if border_color and int(border_width) > 0:
            self._border_rgb = _parse_rgb(border_color, win)
            self._border_hex = _rgb_hex(self._border_rgb)
            self._bw_px = max(1, int(round(int(border_width) * self.scale)))
        else:
            self._border_rgb = self._bg_rgb
            self._border_hex = self._bg_hex
            self._bw_px = 0
        self._r_px = max(0, int(round(int(corner_radius) * self.scale)))
        self.inset: int = _compute_rounded_inset(self._r_px, self._bw_px)

        self.transparent_key: Optional[str] = None
        if sys.platform == "win32":
            key = _pick_transparent_key((self._bg_rgb, self._border_rgb))
            try:
                if _is_ctk(win):
                    win.configure(fg_color=key)
                else:
                    win.configure(bg=key)
                win.attributes("-transparentcolor", key)
                self.transparent_key = key
            except Exception as exc:
                _logger.debug("transparentcolor unavailable: %s", exc)
                self.transparent_key = None

        outer_bg = self.transparent_key or self._bg_hex
        if self.transparent_key is None:
            try:
                if _is_ctk(win):
                    win.configure(fg_color=self._bg_hex)
                else:
                    win.configure(bg=self._bg_hex)
            except Exception:
                pass

        self.canvas = tk.Canvas(
            win, bg=outer_bg, highlightthickness=0, bd=0,
        )
        self.canvas.pack(fill="both", expand=True)

        self.content = tk.Frame(
            self.canvas, bg=self._bg_hex, bd=0, highlightthickness=0,
        )
        self.content.pack(
            fill="both", expand=True, padx=self.inset, pady=self.inset,
        )

        self._photo: Any = None
        self._bg_item: Optional[int] = None
        self._last_size: Tuple[int, int] = (0, 0)
        self._last_render_key: Any = None
        self.canvas.bind("<Configure>", self._on_configure, add="+")

    def _on_configure(self, event: Any = None) -> None:
        w = getattr(event, "width", None) if event is not None else None
        h = getattr(event, "height", None) if event is not None else None
        self.render(w, h)

    def render(self, width: Optional[int] = None, height: Optional[int] = None) -> bool:
        """按给定或当前画布尺寸渲染圆角底图；尺寸与配色未变时 O(1) 跳过。"""
        import tkinter as tk

        try:
            if not self.canvas.winfo_exists():
                return False
            w = int(width if width is not None else self.canvas.winfo_width())
            h = int(height if height is not None else self.canvas.winfo_height())
        except Exception:
            return False
        if w <= 1 or h <= 1:
            return False

        self._last_size = (w, h)
        r = min(self._r_px, w // 2, h // 2)
        bw = min(self._bw_px, w // 2, h // 2)
        outer_hex = self.transparent_key or self._bg_hex
        outer_rgb = _parse_rgb(outer_hex)
        render_key = (w, h, r, bw, self._bg_hex, self._border_hex, outer_hex)
        if render_key == self._last_render_key and self._photo is not None:
            return True

        photo = tk.PhotoImage(width=w, height=h, master=self.win)
        if bw > 0:
            if w > 2 * r:
                photo.put(self._border_hex, to=(r, 0, w - r, bw))
                photo.put(self._border_hex, to=(r, h - bw, w - r, h))
            if h > 2 * r:
                photo.put(self._border_hex, to=(0, r, bw, h - r))
                photo.put(self._border_hex, to=(w - bw, r, w, h - r))
        if w > 2 * bw and h > 2 * r:
            photo.put(self._bg_hex, to=(bw, r, w - bw, h - r))
        if w > 2 * r and h > 2 * bw:
            photo.put(self._bg_hex, to=(r, bw, w - r, h - bw))

        if r > 0:
            tl_rows, tr_rows = _build_rounded_corner_rows(
                r, bw, self._bg_rgb, self._border_rgb, outer_rgb,
            )
            photo.put(" ".join(tl_rows), to=(0, 0))
            photo.put(" ".join(tr_rows), to=(w - r, 0))
            photo.put(" ".join(reversed(tl_rows)), to=(0, h - r))
            photo.put(" ".join(reversed(tr_rows)), to=(w - r, h - r))

        self._photo = photo
        self.canvas._rounded_photo = photo  # 强引用随 canvas 生命周期保活
        self._last_render_key = render_key
        if self._bg_item is None:
            self._bg_item = self.canvas.create_image(0, 0, image=photo, anchor="nw")
        else:
            self.canvas.itemconfig(self._bg_item, image=photo)
        return True

    def set_border_color(self, color: str) -> None:
        """动态修改圆角边框色并立即重绘（如低电量危急闪烁）。"""
        rgb = _parse_rgb(color, self.win)
        hx = _rgb_hex(rgb)
        if hx == self._border_hex and self._bw_px > 0:
            return
        self._border_rgb = rgb
        self._border_hex = hx
        if self._bw_px <= 0:
            self._bw_px = max(1, int(round(2 * self.scale)))
        w, h = self._last_size
        if w > 1 and h > 1:
            self.render(w, h)
        else:
            self.render()

    def configure(self, **kwargs: Any) -> None:
        """兼容 CTkFrame.configure(border_color=...) 调用方式。"""
        if "border_color" in kwargs:
            self.set_border_color(str(kwargs["border_color"]))
        if "fg_color" in kwargs:
            rgb = _parse_rgb(str(kwargs["fg_color"]), self.win)
            self._bg_rgb = rgb
            self._bg_hex = _rgb_hex(rgb)
            try:
                self.content.configure(bg=self._bg_hex)
            except Exception:
                pass
            w, h = self._last_size
            self.render(w or None, h or None)


def create_rounded_surface(
    win: Any,
    *,
    bg: str,
    border_color: str = "",
    border_width: int = 2,
    corner_radius: int = 14,
    dpi_scale: Optional[float] = None,
) -> RoundedWindowSurface:
    """为无边框 Tk/CTk 窗口创建真圆角表面（四角在 Windows 上完全透明）。"""
    return RoundedWindowSurface(
        win,
        bg=bg,
        border_color=border_color,
        border_width=border_width,
        corner_radius=corner_radius,
        dpi_scale=dpi_scale,
    )


__all__ = [
    "apply_window_icon",
    "apply_theme",
    "create_rounded_surface",
    "disable_ctk_background_loops",
    "ensure_ctk_background_loops_disabled",
    "load_ready_customtkinter",
    "register_thread_root",
    "flow_layout",
    "RoundedWindowSurface",
]
