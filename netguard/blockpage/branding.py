"""Offline brand presentation shared by DNS and MITM block responses."""
from __future__ import annotations

import base64
import io
from functools import lru_cache
from threading import Lock

from .. import db

_LOGO_LOCK = Lock()


@lru_cache(maxsize=4)
def _normalized_logo(path: str, modified: int, size: int) -> bytes | None:
    from PIL import Image
    try:
        with Image.open(path) as im:
            if im.width * im.height > 20_000_000:
                return None
            im.thumbnail((156, 156))
            out = io.BytesIO()
            im.convert('RGBA').save(out, format='PNG')
            return out.getvalue()
    except Exception:
        return None


def brand_logo_bytes() -> bytes | None:
    try:
        from client.branding import brand_asset_path
        path = brand_asset_path('badge') or brand_asset_path('logo')
        if path is None:
            return None
        stat = path.stat()
        if stat.st_size > 2 * 1024 * 1024:
            return None
        # Lock includes lookup so concurrent misses don't all decode the same image.
        with _LOGO_LOCK:
            return _normalized_logo(str(path), stat.st_mtime_ns, stat.st_size)
    except Exception:
        return None


def current_brand(*, inline_logo: bool = False) -> dict:
    fields = {'brand_badge': 'brand_badge', 'brand_hint': 'brand_hint', 'brand_accent': 'brand_accent',
              'brand_school': 'brand_school', 'brand_contact': 'brand_contact'}
    brand = {}
    for key, setting in fields.items():
        try:
            brand[key] = db.get_setting(setting, '') or ''
        except Exception:
            brand[key] = ''
    try:
        from client.branding import get_branding, has_cached_branding
        if has_cached_branding():
            cfg = get_branding()
            overrides = cfg.get('text_overrides', {})
            brand.update(brand_badge=overrides.get('blockpage_badge', ''),
                         brand_hint=overrides.get('blockpage_hint', ''),
                         brand_accent=cfg.get('accent_color', ''),
                         brand_school=cfg.get('school_name', ''),
                         brand_contact=cfg.get('contact_line', ''))
    except Exception:
        pass
    logo = brand_logo_bytes()
    brand['brand_logo_url'] = ('data:image/png;base64,' + base64.b64encode(logo).decode('ascii')
                               if inline_logo else '/__brand_logo__') if logo else ''
    return brand
