"""独立 PyAV H.264 流编码器 — 学生投屏 v3 源端用。

与 _hw_h264.py 的关系: _hw_h264 是给 aiortc 打猴子补丁的(远程桌面路径);
这里是脱离 aiortc 的独立编码器,直接产 Annex-B NALU 走二进制 WS 帧。
硬编探测(_try_encoder/probe_hw_encoder)与编码器 options(_HW_OPTS)复用它的。

输出与教师 WebUI WebCodecs (annexb) 一致,学生端 _VideoDecoder(PyAV) 直接可解。
"""
from __future__ import annotations

import fractions
import logging
import time
from typing import List, Tuple

_log = logging.getLogger("client.screenbroadcast_publish")

_SW_OPTS = {"preset": "ultrafast", "tune": "zerolatency"}


def encoder_available() -> bool:
    try:
        import av  # noqa: F401
        return True
    except Exception:
        return False


class H264StreamEncoder:
    """PIL Image → H.264 Annex-B packets。单线程使用(发布循环线程内)。"""

    def __init__(self, width: int, height: int, fps: int,
                 bitrate_kbps: int, prefer: str = "auto"):
        import av
        self._av = av
        self.width = max(2, int(width) & ~1)    # yuv420p 要求偶数边
        self.height = max(2, int(height) & ~1)
        self._fps = max(1, int(fps))

        candidates: List[str] = []
        if prefer not in ("off", "", None):
            from ._hw_h264 import probe_hw_encoder, _try_encoder
            hw = probe_hw_encoder() if prefer == "auto" else (
                prefer if _try_encoder(prefer) else None)
            if hw:
                candidates.append(hw)
        candidates.append("libx264")

        last_exc: Exception | None = None
        for name in candidates:
            try:
                cc = av.CodecContext.create(name, "w")
                cc.width = self.width
                cc.height = self.height
                cc.pix_fmt = "yuv420p"
                cc.bit_rate = max(100, int(bitrate_kbps)) * 1000
                cc.framerate = fractions.Fraction(self._fps, 1)
                cc.time_base = fractions.Fraction(1, 1000)
                if name == "libx264":
                    cc.options = dict(_SW_OPTS)
                else:
                    from ._hw_h264 import _HW_OPTS
                    cc.options = dict(_HW_OPTS.get(name, {}))
                cc.open()
                self._cc = cc
                self.codec_name = name
                break
            except Exception as exc:
                last_exc = exc
        else:
            raise RuntimeError(f"no usable H.264 encoder: {last_exc}")

        self._t0 = time.monotonic()
        _log.info("H264StreamEncoder ready: %s %dx%d @%dfps %dkbps",
                  self.codec_name, self.width, self.height, self._fps, bitrate_kbps)

    def encode_pil(self, img, force_key: bool = False) -> List[Tuple[bytes, bool]]:
        """编码一帧。返回 [(annexb_bytes, is_keyframe), ...](通常 1 包)。"""
        av = self._av
        frame = av.VideoFrame.from_image(img)
        frame = frame.reformat(self.width, self.height, format="yuv420p")
        frame.pts = int((time.monotonic() - self._t0) * 1000)
        frame.time_base = fractions.Fraction(1, 1000)
        frame.pict_type = (av.video.frame.PictureType.I if force_key
                           else av.video.frame.PictureType.NONE)
        out: List[Tuple[bytes, bool]] = []
        for pkt in self._cc.encode(frame):
            out.append((bytes(pkt), bool(pkt.is_keyframe)))
        return out

    def close(self) -> None:
        try:
            # flush(丢弃残余)后关闭
            try:
                list(self._cc.encode(None))
            except Exception:
                pass
            self._cc.close()
        except Exception:
            pass
