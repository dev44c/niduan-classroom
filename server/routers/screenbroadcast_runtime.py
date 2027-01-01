"""Authenticated mpv runtime distribution for screen broadcast clients."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import threading
import time
from collections import OrderedDict
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse

from ..config import get_config
from ..db.aio import run_db
from ..license_guard import require_feature
from ..mpv_runtime import get_player_runtime, get_runtime_zip_path


_CLIENT_TIMESTAMP_HEADER = "X-Client-Timestamp"
_CLIENT_NONCE_HEADER = "X-Client-Nonce"
_CLIENT_SIGNATURE_HEADER = "X-Client-Signature"
_SERVER_SIGNATURE_HEADER = "X-Server-Signature"
_AUTH_WINDOW_SECONDS = 30
_NONCE_CACHE_TTL_SECONDS = (_AUTH_WINDOW_SECONDS * 2) + 1
_NONCE_CACHE_MAX = 4096
_NONCE_RE = re.compile(r"[0-9a-f]{32}")
_SIGNATURE_RE = re.compile(r"[0-9a-f]{64}")
_nonce_lock = threading.Lock()
_nonce_cache: "OrderedDict[str, float]" = OrderedDict()


def _signature_payload(method: str, path: str, timestamp: str, nonce: str) -> bytes:
    return f"{method.upper()}\n{path}\n{timestamp}\n{nonce}".encode("utf-8")


def _response_signature_payload(
    method: str,
    path: str,
    timestamp: str,
    nonce: str,
    content_sha256: str,
    content_size: int,
) -> bytes:
    return (
        f"RESPONSE\n{method.upper()}\n{path}\n{timestamp}\n{nonce}\n"
        f"{content_sha256}\n{content_size}"
    ).encode("utf-8")


def _canonical_json_bytes(payload: dict) -> bytes:
    return json.dumps(
        payload, ensure_ascii=True, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def _signed_response_header(
    request: Request,
    *,
    content_sha256: str,
    content_size: int,
) -> str:
    secret = str(getattr(get_config().server, "secret_key", "") or "")
    timestamp = str(request.state.runtime_request_timestamp)
    nonce = str(request.state.runtime_request_nonce)
    return hmac.new(
        secret.encode("utf-8"),
        _response_signature_payload(
            request.method,
            request.url.path,
            timestamp,
            nonce,
            content_sha256,
            content_size,
        ),
        hashlib.sha256,
    ).hexdigest()


def _archive_info():
    runtime_zip = get_runtime_zip_path()
    if not runtime_zip or not runtime_zip.is_file():
        return None
    before = runtime_zip.stat()
    hasher = hashlib.sha256()
    with runtime_zip.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    after = runtime_zip.stat()
    if before.st_size != after.st_size or before.st_mtime_ns != after.st_mtime_ns:
        return None
    return runtime_zip, hasher.hexdigest(), int(after.st_size)


def _consume_nonce_once(nonce: str, *, now: float) -> bool:
    cutoff = float(now) - _NONCE_CACHE_TTL_SECONDS
    with _nonce_lock:
        while _nonce_cache:
            oldest_nonce, seen_at = next(iter(_nonce_cache.items()))
            if seen_at > cutoff:
                break
            _nonce_cache.pop(oldest_nonce, None)
        if nonce in _nonce_cache:
            return False
        if len(_nonce_cache) >= _NONCE_CACHE_MAX:
            return False
        _nonce_cache[nonce] = float(now)
        return True


async def require_runtime_client(
    request: Request,
    timestamp: Optional[str] = Header(default=None, alias=_CLIENT_TIMESTAMP_HEADER),
    nonce: Optional[str] = Header(default=None, alias=_CLIENT_NONCE_HEADER),
    signature: Optional[str] = Header(default=None, alias=_CLIENT_SIGNATURE_HEADER),
) -> None:
    """Authenticate a signed student request without transporting the raw secret."""
    if not timestamp or not nonce or not signature:
        raise HTTPException(status_code=401, detail="client authentication required")
    timestamp_text = str(timestamp)
    nonce_text = str(nonce).lower()
    signature_text = str(signature).lower()
    try:
        timestamp_value = int(timestamp_text)
    except (TypeError, ValueError):
        raise HTTPException(status_code=403, detail="invalid client credentials")
    now = time.time()
    try:
        expired = abs(now - timestamp_value) > _AUTH_WINDOW_SECONDS
    except OverflowError:
        expired = True
    if expired:
        raise HTTPException(status_code=403, detail="expired client credentials")
    if not _NONCE_RE.fullmatch(nonce_text) or not _SIGNATURE_RE.fullmatch(
        signature_text
    ):
        raise HTTPException(status_code=403, detail="invalid client credentials")
    expected = str(getattr(get_config().server, "secret_key", "") or "")
    expected_signature = hmac.new(
        expected.encode("utf-8"),
        _signature_payload(
            request.method,
            request.url.path,
            timestamp_text,
            nonce_text,
        ),
        hashlib.sha256,
    ).hexdigest()
    if not expected or not hmac.compare_digest(signature_text, expected_signature):
        raise HTTPException(status_code=403, detail="invalid client credentials")
    if not _consume_nonce_once(nonce_text, now=now):
        raise HTTPException(status_code=403, detail="replayed client credentials")
    request.state.runtime_request_timestamp = timestamp_text
    request.state.runtime_request_nonce = nonce_text


router = APIRouter(
    prefix="/api/screenbroadcast/player-runtime",
    tags=["screenbroadcast"],
    dependencies=[
        Depends(require_feature("screenbroadcast")),
        Depends(require_runtime_client),
    ],
)


@router.get("")
async def api_player_runtime(request: Request, response: Response):
    meta = await run_db(get_player_runtime)
    if not meta:
        result = {"available": False}
    else:
        result = {
            "available": True,
            **meta,
            "url": "/api/screenbroadcast/player-runtime/download",
        }
    canonical = _canonical_json_bytes(result)
    response.headers[_SERVER_SIGNATURE_HEADER] = _signed_response_header(
        request,
        content_sha256=hashlib.sha256(canonical).hexdigest(),
        content_size=len(canonical),
    )
    return result


@router.get("/download")
async def api_player_runtime_download(request: Request):
    info = await run_db(_archive_info)
    if info is None:
        raise HTTPException(status_code=404, detail="player runtime unavailable")
    runtime_zip, digest, size = info
    return FileResponse(
        str(runtime_zip),
        filename=runtime_zip.name,
        media_type="application/zip",
        headers={
            _SERVER_SIGNATURE_HEADER: _signed_response_header(
                request,
                content_sha256=digest,
                content_size=size,
            )
        },
    )
