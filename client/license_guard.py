"""Community Edition client-side feature guard.

All included Community Edition modules are enabled out of the box without
requiring a license file.
"""
from __future__ import annotations

import logging
from typing import Iterable

from .license_features import FEATURE_KEYS, resolve_feature

logger = logging.getLogger("client.license_guard")

COMMUNITY_FEATURES: frozenset[str] = frozenset(FEATURE_KEYS)
_current_features: set[str] = set(COMMUNITY_FEATURES)


def set_current_features(features: Iterable[str] | None, expires_at: str = "") -> None:
    global _current_features
    if features is None:
        _current_features = set(COMMUNITY_FEATURES)
    else:
        _current_features = {str(f) for f in features if str(f) in COMMUNITY_FEATURES}


def current_features() -> set[str]:
    return set(_current_features)


def has_feature(feature: str | None) -> bool:
    if feature is None:
        return True
    return feature in _current_features


def is_allowed(module: str, action: str | None = None) -> bool:
    return has_feature(resolve_feature(module, action))


def reject_response(module: str, action: str | None = None) -> dict:
    feat = resolve_feature(module, action) or "unknown"
    logger.warning(
        "client rejected unsupported command: module=%s action=%s feature=%s",
        module,
        action,
        feat,
    )
    return {"ok": False, "error": f"feature_not_licensed:{feat}"}
