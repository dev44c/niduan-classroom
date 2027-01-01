"""Community Edition feature guard.

In Community Edition all included core features are permanently enabled
without requiring a license file or remote activation service.
"""
from __future__ import annotations

from typing import Iterable

from fastapi import HTTPException, status

from .license_features import FEATURE_KEYS, resolve_feature

COMMUNITY_FEATURES: frozenset[str] = frozenset(FEATURE_KEYS)

# Sync provider name -> Community Edition feature key (None = infrastructure)
PROVIDER_TO_FEATURE: dict[str, str | None] = {
    "netguard": "netguard",
    "classroom.app_policy": "classroom.process",
    "classroom.lock_screen": "classroom.lock",
    "classroom.input_lock": "classroom.lock",
    "classroom.desktop_lock": "classroom.lock",
    "classroom.hotkey_block": "classroom.lock",
    "classroom.process_protection": "classroom.process",
    "classroom.checkin": "classroom.checkin",
    "classroom.number_bomb": "classroom.checkin",
    "filemanager.locks": "filemanager",
    "filemanager.submission": "filetransfer",
    "filetransfer.p2p_relay": "filetransfer",
    "screenbroadcast": "screenbroadcast",
    "sysctl.volume_lock": "sysctl",
    "announce.board": "announce",
    "clientlogs.retention": None,
}

_enabled_override: set[str] | None = None


def reset_for_tests() -> None:
    global _enabled_override
    _enabled_override = None


def set_current_features(features: Iterable[str] | None) -> None:
    """Allow unit tests to narrow enabled features if needed."""
    global _enabled_override
    if features is None:
        _enabled_override = None
    else:
        _enabled_override = {str(f) for f in features if str(f) in COMMUNITY_FEATURES}


def current_features() -> set[str]:
    if _enabled_override is not None:
        return set(_enabled_override)
    return set(COMMUNITY_FEATURES)


def effective_license_state() -> dict:
    feats = sorted(current_features())
    return {
        "edition": "community",
        "licensed": True,
        "license_id": "community",
        "file_features": feats,
        "effective_features": feats,
        "overlay_active": False,
        "remote_revoked": False,
        "expired": False,
        "effective_expires_at": None,
        "expiry_source": "never",
        "expiry_status": "never",
        "effective_source": "community",
        "maintenance_mode": False,
        "can_replace_license": False,
        "license_status": "community",
    }


def has_feature(feature: str | None) -> bool:
    if feature is None:
        return True
    return feature in current_features()


class FeatureNotLicensed(HTTPException):
    def __init__(self, feature: str):
        super().__init__(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"feature_not_licensed:{feature}",
        )
        self.feature = feature


class FeatureBlocked(RuntimeError):
    def __init__(self, feature: str, module: str = "", action: str = ""):
        self.feature = feature
        self.module = module
        self.action = action
        super().__init__(f"Feature not enabled in Community Edition: {feature} ({module}.{action})")


def require_feature(feature: str):
    async def _dep() -> None:
        if not has_feature(feature):
            raise FeatureNotLicensed(feature)

    return _dep


def require_any_feature(*features: str):
    keys = tuple(str(f) for f in features if str(f))

    async def _dep() -> None:
        if any(has_feature(k) for k in keys):
            return
        raise FeatureNotLicensed(",".join(keys))

    return _dep


def assert_command_allowed(module: str, action: str | None = None) -> None:
    feat = resolve_feature(module, action)
    if feat is not None and not has_feature(feat):
        raise FeatureBlocked(feat, module, action or "")


def is_command_allowed(module: str, action: str | None = None) -> bool:
    feat = resolve_feature(module, action)
    return has_feature(feat)


def is_provider_allowed(provider_name: str) -> bool:
    if provider_name not in PROVIDER_TO_FEATURE:
        return False
    return has_feature(PROVIDER_TO_FEATURE[provider_name])
