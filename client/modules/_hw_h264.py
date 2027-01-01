"""Opt-in hardware H.264 for aiortc's remote-desktop video track.

aiortc hardcodes libx264 in H264Encoder._encode_frame. This module probes for a
working GPU encoder (NVENC/QSV/AMF) — "compiled into ffmpeg" != "hardware present",
so we actually open AND encode a probe frame — then monkeypatches _encode_frame to
use it, falling back to libx264 per-frame if the HW encoder errors. Off by default.
"""
from __future__ import annotations

import fractions
import logging
from typing import Optional

logger = logging.getLogger("client.modules.remotedesktop_webrtc")

_HW_OPTS = {
    "h264_amf":   {"usage": "ultralowlatency", "quality": "speed", "rc": "cbr"},
    "h264_nvenc": {"preset": "p1", "tune": "ll", "zerolatency": "1"},
    "h264_qsv":   {"preset": "veryfast", "low_power": "1"},
}
_CANDIDATES = ("h264_nvenc", "h264_qsv", "h264_amf")

_probed = False
_probe_result: Optional[str] = None
_installed = False
_chosen: Optional[str] = None


def _try_encoder(name: str) -> bool:
    try:
        import av
        cc = av.CodecContext.create(name, "w")
        cc.width = 320; cc.height = 240; cc.pix_fmt = "yuv420p"
        cc.bit_rate = 800_000
        cc.framerate = fractions.Fraction(30, 1)
        cc.time_base = fractions.Fraction(1, 30)
        cc.options = _HW_OPTS.get(name, {})
        frame = av.VideoFrame(width=320, height=240, format="yuv420p")
        frame.pts = 0; frame.time_base = fractions.Fraction(1, 30)
        list(cc.encode(frame))          # 'compiled in' != 'hw present' — must actually run
        try:
            list(cc.encode(None))
        except Exception:
            pass
        return True
    except Exception as exc:
        logger.debug("hw encoder %s unavailable: %s", name, exc)
        return False


def probe_hw_encoder() -> Optional[str]:
    global _probed, _probe_result
    if _probed:
        return _probe_result
    _probed = True
    for name in _CANDIDATES:
        if _try_encoder(name):
            _probe_result = name
            logger.info("hardware H.264 encoder available: %s", name)
            return name
    logger.info("no hardware H.264 encoder available; using software libx264")
    return None


def _make_hw_codec(name: str, width: int, height: int, bitrate: int):
    import av
    from aiortc.codecs import h264 as _h264
    cc = av.CodecContext.create(name, "w")
    cc.width = width; cc.height = height
    cc.bit_rate = bitrate; cc.pix_fmt = "yuv420p"
    cc.framerate = fractions.Fraction(_h264.MAX_FRAME_RATE, 1)
    cc.time_base = fractions.Fraction(1, _h264.MAX_FRAME_RATE)
    cc.options = _HW_OPTS.get(name, {})
    return cc


def install_hw_h264(preferred: str = "auto") -> Optional[str]:
    global _installed, _chosen
    if preferred in ("off", "", None):
        return None
    if _installed:
        return _chosen
    chosen = probe_hw_encoder() if preferred == "auto" else (
        preferred if _try_encoder(preferred) else None)
    if not chosen:
        return None

    from aiortc.codecs import h264 as _h264
    import av

    _orig = _h264.H264Encoder._encode_frame

    def _hw_encode_frame(self, frame, force_keyframe):
        # (re)create codec if geometry/bitrate drifted — mirror aiortc's own guard
        if self.codec and (
            frame.width != self.codec.width or frame.height != self.codec.height
            or abs(self.target_bitrate - self.codec.bit_rate) / self.codec.bit_rate > 0.1
        ):
            self.buffer_data = b""; self.buffer_pts = None; self.codec = None
        if force_keyframe:
            frame.pict_type = av.video.frame.PictureType.I
        else:
            frame.pict_type = av.video.frame.PictureType.NONE
        if self.codec is None:
            try:
                self.codec = _make_hw_codec(chosen, frame.width, frame.height, self.target_bitrate)
            except Exception as exc:
                logger.warning("hw encoder %s init failed, falling back to libx264: %s", chosen, exc)
                yield from _orig(self, frame, force_keyframe)
                return
        try:
            data = b""
            for pkg in self.codec.encode(frame):
                data += bytes(pkg)
            if data:
                yield from self.__class__._split_bitstream(data)
        except Exception as exc:
            logger.warning("hw encode failed mid-stream, reverting to libx264: %s", exc)
            self.codec = None
            yield from _orig(self, frame, force_keyframe)

    _h264.H264Encoder._encode_frame = _hw_encode_frame
    _installed = True
    _chosen = chosen
    logger.info("aiortc H264Encoder patched to use %s", chosen)
    return chosen


def _reset_for_tests() -> None:
    global _probed, _probe_result, _installed, _chosen
    _probed = False
    _probe_result = None
    _installed = False
    _chosen = None
