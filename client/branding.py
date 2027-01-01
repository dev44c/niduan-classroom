"""Community Edition static default UI titles (no OEM branding)."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

DEFAULT_PRODUCT_NAME = "拟端电子教室"
DEFAULT_SUBTITLE = "社区版"


def get_branding() -> dict[str, Any]:
    return {
        "product_name": DEFAULT_PRODUCT_NAME,
        "subtitle": DEFAULT_SUBTITLE,
        "primary_color": "#3696ee",
    }


def has_cached_branding() -> bool:
    return False


def brand_window_title(suffix: str = "") -> str:
    if suffix:
        return f"{DEFAULT_PRODUCT_NAME} - {suffix}"
    return DEFAULT_PRODUCT_NAME


def brand_asset_path(kind: str) -> Path | None:
    return None


def brand_icon_path(name: str, ext: str = "ico") -> Path | None:
    return None


def accent_color(default: str = "#3b82f6") -> str:
    return default


def subscribe(callback: Callable[[dict[str, Any]], None]) -> Callable[[], None]:
    def _unsubscribe() -> None:
        pass

    return _unsubscribe


def unsubscribe(callback: Callable[[dict[str, Any]], None]) -> None:
    pass


def get_accent_color(default: str = "#3b82f6") -> str:
    return default


def get_lock_screen_title(default: str = "课堂锁屏") -> str:
    return default


def get_lock_screen_subtitle(default: str = "请专注听讲") -> str:
    return default
