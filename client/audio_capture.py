"""麦克风采集 → aiortc 音频轨(WASAPI 输入设备)。

与 remotedesktop_webrtc.SystemAudioTrack 同构(线程抓帧 → 非阻塞队列 → recv()),
区别:打开**输入**设备而非 WASAPI loopback。无麦克风设备时调用方应跳过音频轨。
"""
from __future__ import annotations

import fractions
import logging
import queue
import threading
from typing import Optional

logger = logging.getLogger("client.screenbroadcast_publish")

# aiortc/av 懒解析:开机不 import,首次建麦克风轨才拉入。
_MicrophoneTrackCls = None


def _media_stream_track_base():
    """返回 aiortc 的 MediaStreamTrack;不可用时返回 object(保持原降级语义)。"""
    try:
        from aiortc.mediastreams import MediaStreamTrack as _base
        return _base
    except Exception:  # pragma: no cover
        return object


def pick_input_device(pyaudio_mod) -> Optional[int]:
    """返回可用输入设备 index;优先默认输入设备,否则首个 maxInputChannels>0。"""
    try:
        info = pyaudio_mod.get_default_input_device_info()
        idx = info.get("index")
        if idx is not None:
            return int(idx)
    except Exception:
        pass
    try:
        for i in range(pyaudio_mod.get_device_count()):
            dev = pyaudio_mod.get_device_info_by_index(i)
            if int(dev.get("maxInputChannels", 0)) > 0:
                return i
    except Exception:
        pass
    return None


def microphone_track_cls():
    """首次调用时 import aiortc 并构造 MicrophoneTrack,之后复用缓存。"""
    global _MicrophoneTrackCls
    if _MicrophoneTrackCls is None:
        _base = _media_stream_track_base()

        class MicrophoneTrack(_base):
            kind = "audio"

            def __init__(self, samplerate: int = 48000, channels: int = 1, frame_ms: int = 20):
                if _base is not object:
                    super().__init__()
                self._samplerate = samplerate
                self._channels = channels
                self._samples = int(samplerate * frame_ms / 1000)
                self._q: "queue.Queue" = queue.Queue(maxsize=8)
                self._stop = threading.Event()
                self._pts = 0
                self._audio = None
                self._stream = None
                self._thread: Optional[threading.Thread] = None
                self._start_capture()

            def _start_capture(self) -> None:
                try:
                    import pyaudiowpatch as pyaudio  # type: ignore
                except Exception as exc:
                    logger.warning("pyaudiowpatch unavailable, mic disabled: %s", exc)
                    return
                self._audio = pyaudio.PyAudio()
                dev_index = pick_input_device(self._audio)
                if dev_index is None:
                    logger.warning("no microphone input device found, mic disabled")
                    return
                self._stream = self._audio.open(
                    format=pyaudio.paInt16, channels=self._channels, rate=self._samplerate,
                    input=True, input_device_index=dev_index, frames_per_buffer=self._samples,
                )
                self._thread = threading.Thread(target=self._loop, daemon=True, name="mic-capture")
                self._thread.start()
                logger.info("microphone capture started: device=%d rate=%d", dev_index, self._samplerate)

            @property
            def available(self) -> bool:
                return self._stream is not None

            def _loop(self) -> None:
                while not self._stop.is_set():
                    try:
                        data = self._stream.read(self._samples, exception_on_overflow=False)
                    except Exception as exc:
                        logger.debug("mic read error: %s", exc)
                        break
                    try:
                        self._q.put_nowait(data)
                    except queue.Full:
                        pass

            async def recv(self):
                import asyncio
                try:
                    import av  # type: ignore
                except Exception:
                    av = None
                if av is None or not self.available:
                    await asyncio.sleep(0.02)
                    raise RuntimeError("microphone unavailable")
                loop = asyncio.get_running_loop()
                data = await loop.run_in_executor(None, self._q.get)
                layout = "mono" if self._channels == 1 else "stereo"
                frame = av.AudioFrame(format="s16", layout=layout, samples=self._samples)
                frame.sample_rate = self._samplerate
                frame.pts = self._pts
                frame.time_base = fractions.Fraction(1, self._samplerate)
                self._pts += self._samples
                frame.planes[0].update(data)
                return frame

            def stop(self) -> None:
                self._stop.set()
                if self._thread is not None:
                    self._thread.join(timeout=1.0)
                try:
                    if self._stream is not None:
                        self._stream.stop_stream()
                        self._stream.close()
                except Exception as exc:
                    logger.debug("mic stream close error: %s", exc)
                finally:
                    self._stream = None
                try:
                    if self._audio is not None:
                        self._audio.terminate()
                except Exception as exc:
                    logger.debug("pyaudio terminate error: %s", exc)
                if _base is not object:
                    try:
                        super().stop()
                    except Exception as exc:
                        logger.debug("MediaStreamTrack stop error: %s", exc)
        _MicrophoneTrackCls = MicrophoneTrack
    return _MicrophoneTrackCls
