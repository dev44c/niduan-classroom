"""统一屏幕捕获抽象 - 优先 DXGI Desktop Duplication (dxcam),失败回退 mss。

动机:
- mss 走 GDI BitBlt,帧率低 (~15fps),且对部分 AV 自保护窗口会丢失画面。
- dxcam 走 DXGI DWM 合成后的帧,帧率高、CPU 低,对层叠/合成类特殊窗口更友好。

契约:
- `ScreenCapturer(target_fps)` 会优先尝试 dxcam,失败时自动回退 mss。
- `grab()` 返回 PIL.Image (RGB);未就绪/异常时返回 None。
- `close()` 释放资源,重复调用安全。
- `backend` 属性可用于日志区分 "dxcam" / "mss"。
"""

from __future__ import annotations

import logging
import time
from typing import Optional

logger = logging.getLogger(__name__)


class ScreenCapturer:
    def __init__(self, target_fps: int = 30, monitor_index: Optional[int] = None):
        """target_fps: 目标帧率。

        monitor_index:
          - None (默认): 优先 dxcam 抓主显示器，失败回退 mss 主屏 —— 帧率最高。
          - 0: mss 抓"全部屏幕"(虚拟桌面合并)。
          - 1: 主显示器；2+: 其它显示器。指定具体显示器时强制走 mss(dxcam
               跨屏选择不稳)，帧率略低但可靠。
        """
        self._target_fps = max(1, int(target_fps))
        self._monitor_index = monitor_index
        self._backend = ""
        self._dxcam = None
        self._mss = None
        self._mss_monitor = None
        self.width = 0
        self.height = 0
        # 主显示器虚拟桌面坐标原点恒为 (0, 0);多显示器时 mss 会在 _init_mss 覆盖
        self.left = 0
        self.top = 0

        if monitor_index is not None:
            # 明确指定显示器 → 强制 mss(可精确选屏)
            self._init_mss(monitor_index)
        elif not self._try_dxcam():
            self._init_mss()

    @property
    def backend(self) -> str:
        return self._backend

    @property
    def target_fps(self) -> int:
        return self._target_fps

    def reconfigure_fps(self, target_fps: int) -> None:
        """Apply a new requested capture rate without replacing this capturer."""
        target_fps = max(1, int(target_fps))
        if target_fps == self._target_fps:
            return
        if self._backend == "dxcam" and self._dxcam is not None:
            self._dxcam.stop()
            self._dxcam.start(target_fps=target_fps, video_mode=True)
        self._target_fps = target_fps
        logger.info("Screen capturer reconfigured: %s @ %dfps", self._backend, target_fps)

    def _try_dxcam(self) -> bool:
        try:
            import dxcam  # type: ignore
        except ImportError:
            logger.info("dxcam not installed, falling back to mss")
            return False
        except Exception as exc:
            logger.warning("dxcam import error (%s), falling back to mss", exc)
            return False

        cam = None
        try:
            # processor_backend="numpy": dxcam 0.3.0 默认用 "cv2" 后处理后端,
            # 它会在采集线程里 lazy import cv2;客户端未装 opencv 时整个采集循环
            # 崩溃(ModuleNotFoundError: cv2)、首帧永不就绪。numpy 后端走自带的
            # 编译 Cython kernels(_numpy_kernels.pyd),不依赖 cv2。
            # max_buffer_len=2: dxcam 默认 8 帧环形缓冲(1080p ~50MB, 4K ~200MB);
            # video_mode=True 并发采集的最小安全值是 2,直接削减 75% 常驻采集内存。
            try:
                cam = dxcam.create(output_color="RGB", processor_backend="numpy", max_buffer_len=2)
            except TypeError:
                cam = dxcam.create(output_color="RGB", processor_backend="numpy")
            if cam is None:
                logger.warning("dxcam.create() returned None (驱动不兼容?), falling back to mss")
                return False
            # video_mode=True 使得 get_latest_frame() 阻塞到下一帧就绪,
            # 由 dxcam 自身做帧率控制,调用方无需再额外 sleep。
            cam.start(target_fps=self._target_fps, video_mode=True)
            probe = None
            for _ in range(5):
                probe = cam.get_latest_frame()
                if probe is not None:
                    break
                time.sleep(0.05)
            if probe is None:
                logger.warning("dxcam 启动后首帧未就绪,falling back to mss")
                self._release_cam(cam)
                return False
            h, w = probe.shape[:2]
            self.width = int(w)
            self.height = int(h)
            self._dxcam = cam
            self._backend = "dxcam"
            logger.info("Screen capturer: dxcam %dx%d @ %dfps", self.width, self.height, self._target_fps)
            return True
        except Exception as exc:
            logger.warning("dxcam setup failed (%s), falling back to mss", exc)
            if cam is not None:
                self._release_cam(cam)
            return False

    @staticmethod
    def _release_cam(cam) -> None:
        """彻底释放一台 dxcam 相机:stop() 仅停采集线程,而 dxcam 0.3.0 用
        device/output 元组做单例缓存,不 release 会让后续 create() 返回这台
        失败的旧实例("DXCamera instance already exists")。"""
        try:
            cam.stop()
        except Exception:
            pass
        try:
            cam.release()
        except Exception:
            pass

    def _init_mss(self, monitor_index: Optional[int] = None) -> None:
        import mss
        self._mss = mss.mss()
        mons = self._mss.monitors
        idx = 1  # 默认主屏
        if monitor_index is not None and 0 <= int(monitor_index) < len(mons):
            idx = int(monitor_index)
        mon = mons[idx]
        self._mss_monitor = mon
        self.width = int(mon["width"])
        self.height = int(mon["height"])
        self.left = int(mon.get("left", 0))
        self.top = int(mon.get("top", 0))
        self._backend = "mss"
        logger.info("Screen capturer: mss[%d] %dx%d (offset=%d,%d)", idx, self.width, self.height, self.left, self.top)

    def grab(self):
        """抓一帧原始桌面(不含光标);返回 PIL.Image(RGB),未就绪/异常返回 None。

        光标不再在此合成 —— 远程桌面走光标解耦(经 DataChannel 下发),录屏/VNC
        改由 latest_frame(with_cursor=True) 在自己的副本上合成。
        """
        from PIL import Image
        if self._backend == "dxcam":
            try:
                frame = self._dxcam.get_latest_frame()
                if frame is None:
                    return None
                return Image.fromarray(frame, "RGB")
            except Exception as exc:
                logger.debug("dxcam grab error: %s", exc)
                return None
        if self._backend == "mss":
            try:
                shot = self._mss.grab(self._mss_monitor)
                return Image.frombytes("RGB", shot.size, shot.rgb)
            except Exception as exc:
                logger.debug("mss grab error: %s", exc)
                return None
        return None

    def close(self) -> None:
        if self._dxcam is not None:
            self._release_cam(self._dxcam)
            self._dxcam = None
        if self._mss is not None:
            try:
                self._mss.close()
            except Exception:
                pass
            self._mss = None
        self._backend = ""

    def monitor_dict(self) -> dict:
        """兼容 mss monitor dict 格式,VNC 坐标换算会用到。"""
        return {
            "left": self.left,
            "top": self.top,
            "width": self.width,
            "height": self.height,
        }


def composite_cursor(img, left=0, top=0):
    """在帧的【副本】上合成当前鼠标光标并返回(失败静默返回原图)。

    绝不原地改传入帧 —— broker 的 _latest 被多个订阅者共享。
    """
    out = img.copy()
    try:
        from ._cursor_overlay import draw_cursor
        return draw_cursor(out, left, top)
    except Exception as exc:
        logger.debug("composite_cursor error: %s", exc)
        return out


def normalize_monitor_index(mi):
    """归一化远程桌面显示器选择。

    - None / 空 / 1(主屏) → None：走默认采集(dxcam 高帧率，主屏原点 0,0)。
    - 0 → 全部屏幕(mss 合并虚拟桌面)。
    - >=2 → 指定显示器(mss)。
    """
    if mi is None or str(mi) == "":
        return None
    try:
        v = int(mi)
    except (TypeError, ValueError):
        return None
    return None if v == 1 else v


def enumerate_monitors() -> list:
    """枚举可用显示器(供远程桌面"切换显示器")。

    index 0 = 全部屏幕(虚拟桌面合并)，1 = 主显示器，2+ = 其它。
    无 mss / 异常时返回空列表。
    """
    try:
        import mss
    except Exception:
        return []
    try:
        with mss.mss() as sct:
            out = []
            for i, mon in enumerate(sct.monitors):
                out.append({
                    "index": i,
                    "left": int(mon["left"]),
                    "top": int(mon["top"]),
                    "width": int(mon["width"]),
                    "height": int(mon["height"]),
                    "label": "全部屏幕" if i == 0 else f"显示器 {i}",
                })
            return out
    except Exception as exc:
        logger.warning("enumerate_monitors failed: %s", exc)
        return []
