"""WebRTC 接收端音频播放:av.AudioFrame → pyaudiowpatch 输出流。

播放失败(无输出设备等)仅静音,不影响视频渲染。
"""
from __future__ import annotations

import logging
from typing import Optional

_log = logging.getLogger("client.screenbroadcast_webrtc")


def frame_to_pcm16(frame) -> bytes:
    """av.AudioFrame → s16 交织 PCM 字节。"""
    arr = frame.to_ndarray(format="s16")
    return arr.tobytes()


class AudioPlayer:
    def __init__(self):
        self._audio = None
        self._stream = None
        self._samplerate = 0
        self._channels = 0

    def start(self, samplerate: int = 48000, channels: int = 1) -> None:
        try:
            import pyaudiowpatch as pyaudio  # type: ignore
        except Exception as exc:
            _log.warning("pyaudiowpatch unavailable, playback disabled: %s", exc)
            return
        try:
            self._audio = pyaudio.PyAudio()
            self._stream = self._audio.open(
                format=pyaudio.paInt16, channels=channels, rate=samplerate, output=True)
            self._samplerate = samplerate
            self._channels = channels
            _log.info("audio playback started: rate=%d ch=%d", samplerate, channels)
        except Exception as exc:
            _log.warning("audio output open failed, muted: %s", exc)
            self._stream = None

    def play(self, frame) -> None:
        if self._stream is None:
            return
        try:
            self._stream.write(frame_to_pcm16(frame))
        except Exception as exc:
            _log.debug("audio write error: %s", exc)

    def stop(self) -> None:
        try:
            if self._stream is not None:
                self._stream.stop_stream(); self._stream.close()
        except Exception as exc:
            _log.debug("audio stream close error (ignored): %s", exc)
        try:
            if self._audio is not None:
                self._audio.terminate()
        except Exception as exc:
            _log.debug("pyaudio terminate error (ignored): %s", exc)
        self._stream = None
        self._audio = None
