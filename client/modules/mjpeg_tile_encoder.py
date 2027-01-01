"""Deterministic incremental MJPEG tile encoder for compatibility streams."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from io import BytesIO
from typing import Optional


@dataclass(frozen=True)
class EncodedTileFrame:
    header: dict
    payload: bytes


class MjpegTileEncoder:
    def __init__(
        self,
        grid_x: int = 8,
        grid_y: int = 8,
        quality: int = 50,
        keyframe_every: int = 60,
    ):
        self.grid_x = int(grid_x)
        self.grid_y = int(grid_y)
        self.quality = int(quality)
        self.keyframe_every = int(keyframe_every)
        self._hashes: list[bytes] = []
        self._image_size = (0, 0)
        self._frame_count = 0

    def reset(self) -> None:
        self._hashes = []
        self._image_size = (0, 0)
        self._frame_count = 0

    def encode(self, image, force_key: bool = False) -> Optional[EncodedTileFrame]:
        rgb = image.convert("RGB")
        width, height = rgb.size
        size_changed = self._image_size != (width, height)
        periodic = bool(
            self.keyframe_every > 0
            and self._frame_count > 0
            and (self._frame_count + 1) % self.keyframe_every == 0
        )
        hashes: list[bytes] = []
        tiles = []
        payload_parts = []
        full = bool(force_key or not self._hashes or size_changed or periodic)

        for row in range(self.grid_y):
            top = height * row // self.grid_y
            bottom = height * (row + 1) // self.grid_y
            for column in range(self.grid_x):
                left = width * column // self.grid_x
                right = width * (column + 1) // self.grid_x
                tile = rgb.crop((left, top, right, bottom))
                sampled = tile.resize((min(16, tile.width), min(16, tile.height)))
                digest = hashlib.blake2s(sampled.tobytes(), digest_size=8).digest()
                index = row * self.grid_x + column
                hashes.append(digest)
                if full or index >= len(self._hashes) or digest != self._hashes[index]:
                    output = BytesIO()
                    tile.save(output, "JPEG", quality=self.quality)
                    encoded = output.getvalue()
                    payload_parts.append(encoded)
                    tiles.append({"i": index, "len": len(encoded)})

        self._hashes = hashes
        self._image_size = (width, height)
        self._frame_count += 1
        if not tiles:
            return None
        return EncodedTileFrame(
            header={
                "codec": "mjpeg_tiles",
                "grid": [self.grid_x, self.grid_y],
                "tiles": tiles,
                "full": full,
                "key": full,
                "w": width,
                "h": height,
            },
            payload=b"".join(payload_parts),
        )
