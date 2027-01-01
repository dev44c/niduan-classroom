"""Verified, origin-aware mpv runtime cache for screen broadcast."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import shutil
import stat
import tempfile
import threading
import time
import uuid
import zipfile
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Callable, Optional
from urllib.parse import urlparse


_logger = logging.getLogger("client.screenbroadcast.runtime")
_PROGRAMDATA = Path(os.environ.get("PROGRAMDATA", "C:/ProgramData"))
_DEFAULT_CACHE_ROOT = (
    _PROGRAMDATA / "ClassroomControl" / "client" / "players" / "screenbroadcast"
)
_METADATA_PATH = "/api/screenbroadcast/player-runtime"
_DOWNLOAD_PATH = "/api/screenbroadcast/player-runtime/download"
_CLIENT_TIMESTAMP_HEADER = "X-Client-Timestamp"
_CLIENT_NONCE_HEADER = "X-Client-Nonce"
_CLIENT_SIGNATURE_HEADER = "X-Client-Signature"
_SERVER_SIGNATURE_HEADER = "X-Server-Signature"
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_NONCE_RE = re.compile(r"[0-9a-f]{32}")
_COPY_CHUNK_SIZE = 1024 * 1024
_MARKER_NAME = ".runtime-sha256"
_MANIFEST_NAME = ".runtime-manifest.json"
_MANIFEST_VERSION = 2
_REPARSE_ATTRIBUTE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{number}" for number in range(1, 10)),
    *(f"LPT{number}" for number in range(1, 10)),
    *(f"COM{number}" for number in "¹²³"),
    *(f"LPT{number}" for number in "¹²³"),
}


def _http_base_from_ws_url(ws_url: str) -> str:
    parsed = urlparse(str(ws_url or "").strip())
    if parsed.scheme not in ("ws", "wss") or not parsed.netloc:
        return ""
    scheme = "https" if parsed.scheme == "wss" else "http"
    return f"{scheme}://{parsed.netloc}"


def _default_config_loader():
    from client.config import load_config

    return load_config()


def _default_session():
    import requests

    session = requests.Session()
    session.verify = False
    session.trust_env = False
    return session


class BroadcastPlayerRuntime:
    """Download, verify, and atomically cache a portable mpv runtime."""

    def __init__(
        self,
        cache_root: Optional[Path] = None,
        *,
        session=None,
        config_loader: Optional[Callable] = None,
    ) -> None:
        self._cache_root = (
            Path(cache_root) if cache_root is not None else _DEFAULT_CACHE_ROOT
        )
        self._session = session
        self._config_loader = config_loader or _default_config_loader
        self._local_http_base = ""
        self._lock = threading.Lock()

    def set_local_http_base(self, ws_url: str) -> None:
        self._local_http_base = _http_base_from_ws_url(ws_url) if ws_url else ""

    def _config(self):
        return self._config_loader()

    def _get_http_base(self, origin: str = "") -> str:
        if str(origin or "").strip().lower() == "local" and self._local_http_base:
            return self._local_http_base
        try:
            return _http_base_from_ws_url(getattr(self._config().server, "url", ""))
        except Exception:
            return ""

    def _signed_headers(self, method: str, path: str, *, accept: str) -> dict[str, str]:
        secret = str(getattr(self._config().server, "secret_key", "") or "")
        if not secret:
            raise ValueError("client secret is unavailable")
        timestamp = str(int(time.time()))
        nonce = secrets.token_hex(16)
        payload = f"{method.upper()}\n{path}\n{timestamp}\n{nonce}".encode("utf-8")
        signature = hmac.new(
            secret.encode("utf-8"), payload, hashlib.sha256
        ).hexdigest()
        return {
            _CLIENT_TIMESTAMP_HEADER: timestamp,
            _CLIENT_NONCE_HEADER: nonce,
            _CLIENT_SIGNATURE_HEADER: signature,
            "Accept": accept,
        }

    @staticmethod
    def _canonical_json_bytes(payload: dict) -> bytes:
        return json.dumps(
            payload, ensure_ascii=True, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")

    def _verify_response_signature(
        self,
        response,
        request_headers: dict[str, str],
        *,
        method: str,
        path: str,
        content_sha256: str,
        content_size: int,
    ) -> None:
        secret = str(getattr(self._config().server, "secret_key", "") or "")
        received = str(response.headers.get(_SERVER_SIGNATURE_HEADER, "") or "").lower()
        if not secret or not _SHA256_RE.fullmatch(received):
            raise ValueError("missing runtime response authentication")
        payload = (
            f"RESPONSE\n{method.upper()}\n{path}\n"
            f"{request_headers[_CLIENT_TIMESTAMP_HEADER]}\n"
            f"{request_headers[_CLIENT_NONCE_HEADER]}\n"
            f"{content_sha256}\n{content_size}"
        ).encode("utf-8")
        expected = hmac.new(
            secret.encode("utf-8"), payload, hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(received, expected):
            raise ValueError("invalid runtime response authentication")

    def _http_session(self):
        if self._session is None:
            self._session = _default_session()
        return self._session

    def ensure(self, origin: str) -> Optional[str]:
        """Return a verified mpv.exe, downloading from the command origin if needed."""
        with self._lock:
            started = time.monotonic()
            _logger.info(
                "screen broadcast player runtime preparation started: origin=%s",
                str(origin or "remote"),
            )
            try:
                result = self._ensure(origin)
            except Exception:
                # Authentication material is carried only in a header. Keep error logs
                # deliberately generic so credentials can never be interpolated.
                _logger.warning("screen broadcast player runtime preparation failed")
                result = None
            resolved = result or self._safe_existing_runtime()
            if resolved:
                _logger.info(
                    "screen broadcast player runtime ready: elapsed=%.1fs",
                    time.monotonic() - started,
                )
            return resolved

    def _safe_existing_runtime(self) -> Optional[str]:
        try:
            return self._find_existing_runtime()
        except OSError:
            return None

    def _ensure(self, origin: str) -> Optional[str]:
        base = self._get_http_base(origin)
        if not base:
            return None
        session = self._http_session()
        request_headers = self._signed_headers(
            "GET", _METADATA_PATH, accept="application/json"
        )
        response = session.get(
            base + _METADATA_PATH,
            headers=request_headers,
            timeout=15,
            allow_redirects=False,
        )
        try:
            response.raise_for_status()
            meta = response.json()
            if not isinstance(meta, dict):
                raise ValueError("invalid runtime metadata")
            canonical = self._canonical_json_bytes(meta)
            self._verify_response_signature(
                response,
                request_headers,
                method="GET",
                path=_METADATA_PATH,
                content_sha256=hashlib.sha256(canonical).hexdigest(),
                content_size=len(canonical),
            )
        finally:
            response.close()
        if not meta.get("available"):
            return None

        digest = str(meta.get("sha256") or "").strip().lower()
        if not _SHA256_RE.fullmatch(digest):
            raise ValueError("invalid runtime sha256 metadata")
        try:
            expected_size = int(meta.get("size"))
        except (TypeError, ValueError) as exc:
            raise ValueError("invalid runtime size metadata") from exc
        if expected_size <= 0:
            raise ValueError("invalid runtime size metadata")

        cached = self._runtime_in_dir(self._cache_root / digest, digest)
        if cached:
            return cached

        download_path = str(meta.get("url") or "")
        parsed_download = urlparse(download_path)
        if (
            parsed_download.scheme
            or parsed_download.netloc
            or parsed_download.query
            or parsed_download.fragment
            or parsed_download.path != _DOWNLOAD_PATH
        ):
            raise ValueError("invalid runtime download path")
        return self._download_and_extract(
            base + _DOWNLOAD_PATH,
            expected_digest=digest,
            expected_size=expected_size,
        )

    def _download_and_extract(
        self,
        url: str,
        *,
        expected_digest: str,
        expected_size: int,
    ) -> str:
        self._cache_root.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(
            prefix=".download-", suffix=".zip", dir=str(self._cache_root)
        )
        os.close(fd)
        temp_zip = Path(temp_name)
        response = None
        try:
            request_headers = self._signed_headers(
                "GET", _DOWNLOAD_PATH, accept="application/zip"
            )
            response = self._http_session().get(
                url,
                headers=request_headers,
                timeout=60,
                stream=True,
                allow_redirects=False,
            )
            response.raise_for_status()
            self._verify_response_signature(
                response,
                request_headers,
                method="GET",
                path=_DOWNLOAD_PATH,
                content_sha256=expected_digest,
                content_size=expected_size,
            )
            hasher = hashlib.sha256()
            written = 0
            next_progress = 10
            with temp_zip.open("wb") as output:
                for chunk in response.iter_content(chunk_size=_COPY_CHUNK_SIZE):
                    if not chunk:
                        continue
                    written += len(chunk)
                    if written > expected_size:
                        raise ValueError("runtime download exceeds expected size")
                    hasher.update(chunk)
                    output.write(chunk)
                    progress = int(written * 100 / expected_size)
                    if progress >= next_progress:
                        _logger.info(
                            "screen broadcast player runtime download: %d%%",
                            min(100, progress),
                        )
                        next_progress = ((progress // 10) + 1) * 10
            if written != expected_size:
                raise ValueError("runtime download size mismatch")
            if not hmac.compare_digest(hasher.hexdigest(), expected_digest):
                raise ValueError("runtime download digest mismatch")
            response_auth = {
                "request_timestamp": request_headers[_CLIENT_TIMESTAMP_HEADER],
                "request_nonce": request_headers[_CLIENT_NONCE_HEADER],
                "response_signature": str(
                    response.headers.get(_SERVER_SIGNATURE_HEADER, "") or ""
                ).lower(),
            }
            return self._extract_verified(
                temp_zip,
                expected_digest,
                response_auth=response_auth,
            )
        finally:
            if response is not None:
                response.close()
            try:
                temp_zip.unlink()
            except FileNotFoundError:
                pass

    @staticmethod
    def _validated_member_parts(info: zipfile.ZipInfo) -> tuple[str, ...]:
        name = str(info.filename or "")
        if not name or "\x00" in name:
            raise ValueError("unsafe empty zip member")
        normalized = name.replace("\\", "/")
        posix_path = PurePosixPath(normalized)
        windows_path = PureWindowsPath(name)
        if (
            posix_path.is_absolute()
            or windows_path.is_absolute()
            or bool(windows_path.drive)
            or any(part == ".." for part in posix_path.parts)
        ):
            raise ValueError("unsafe zip member path")
        raw_parts = normalized.split("/")
        if info.is_dir() and raw_parts and raw_parts[-1] == "":
            raw_parts.pop()
        if any(not part or part in (".", "..") for part in raw_parts):
            raise ValueError("unsafe ambiguous zip member path")
        for part in raw_parts:
            if ":" in part or part.endswith((" ", ".")):
                raise ValueError("unsafe Windows zip member path")
            device_name = part.split(".", 1)[0].upper()
            if device_name in _WINDOWS_RESERVED_NAMES:
                raise ValueError("unsafe Windows device zip member")
        parts = tuple(raw_parts)
        if not parts:
            raise ValueError("unsafe empty zip member")

        unix_mode = (info.external_attr >> 16) & 0xFFFF
        file_type = stat.S_IFMT(unix_mode)
        if file_type not in (0, stat.S_IFREG, stat.S_IFDIR):
            raise ValueError("unsafe special zip member")
        return parts

    def _extract_verified(
        self,
        zip_path: Path,
        digest: str,
        *,
        response_auth: Optional[dict] = None,
    ) -> str:
        """Validate every member, extract manually, then atomically promote staging."""
        digest = str(digest or "").strip().lower()
        if not _SHA256_RE.fullmatch(digest):
            raise ValueError("invalid runtime digest")
        self._cache_root.mkdir(parents=True, exist_ok=True)
        staging = self._cache_root / f".staging-{digest}-{uuid.uuid4().hex}"
        target = self._cache_root / digest
        backup = None
        try:
            with zipfile.ZipFile(zip_path, "r") as archive:
                validated = [
                    (info, self._validated_member_parts(info))
                    for info in archive.infolist()
                ]
                staging.mkdir()
                for info, parts in validated:
                    destination = staging.joinpath(*parts)
                    if info.is_dir():
                        destination.mkdir(parents=True, exist_ok=True)
                        continue
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(info, "r") as source, destination.open(
                        "xb"
                    ) as output:
                        shutil.copyfileobj(source, output, length=_COPY_CHUNK_SIZE)

            mpv_candidates = [
                path
                for path in staging.rglob("mpv.exe")
                if path.is_file() and not path.is_symlink()
            ]
            if not mpv_candidates:
                raise ValueError("runtime archive does not contain mpv.exe")
            mpv_relative = mpv_candidates[0].relative_to(staging)
            staged_files = self._collect_regular_files(staging)
            records = []
            for relative, (path, file_stat) in sorted(staged_files.items()):
                records.append(
                    {
                        "path": relative,
                        "size": int(file_stat.st_size),
                        "sha256": self._sha256_regular_file(path),
                    }
                )
            manifest = {
                "version": _MANIFEST_VERSION,
                "archive_sha256": digest,
                "archive_size": int(zip_path.stat().st_size),
                "mpv_path": mpv_relative.as_posix(),
                "files": records,
                "response_auth": dict(response_auth or {}),
            }
            manifest["cache_signature"] = self._cache_manifest_signature(manifest)
            (staging / _MARKER_NAME).write_text(digest, encoding="ascii")
            (staging / _MANIFEST_NAME).write_text(
                json.dumps(manifest, ensure_ascii=True, separators=(",", ":")),
                encoding="utf-8",
            )

            if target.exists():
                existing = self._runtime_in_dir(target, digest)
                if existing:
                    return existing
                backup = self._cache_root / f".invalid-{digest}-{uuid.uuid4().hex}"
                os.replace(target, backup)
            try:
                os.replace(staging, target)
            except Exception:
                if backup is not None and backup.exists() and not target.exists():
                    os.replace(backup, target)
                    backup = None
                raise
            if backup is not None:
                shutil.rmtree(backup, ignore_errors=True)
                backup = None
            return str(target / mpv_relative)
        finally:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
            if backup is not None and backup.exists():
                if not target.exists():
                    try:
                        os.replace(backup, target)
                    except OSError:
                        pass

    @staticmethod
    def _is_reparse(file_stat) -> bool:
        return bool(getattr(file_stat, "st_file_attributes", 0) & _REPARSE_ATTRIBUTE)

    @classmethod
    def _collect_regular_files(cls, directory: Path) -> dict[str, tuple[Path, object]]:
        found: dict[str, tuple[Path, object]] = {}
        pending = [directory]
        while pending:
            current = pending.pop()
            for path in current.iterdir():
                file_stat = path.lstat()
                if stat.S_ISLNK(file_stat.st_mode) or cls._is_reparse(file_stat):
                    raise ValueError("runtime cache contains link or reparse entry")
                if stat.S_ISDIR(file_stat.st_mode):
                    pending.append(path)
                    continue
                if not stat.S_ISREG(file_stat.st_mode):
                    raise ValueError("runtime cache contains special file")
                relative = path.relative_to(directory).as_posix()
                found[relative] = (path, file_stat)
        return found

    @classmethod
    def _sha256_regular_file(cls, path: Path) -> str:
        before = path.lstat()
        if (
            not stat.S_ISREG(before.st_mode)
            or stat.S_ISLNK(before.st_mode)
            or cls._is_reparse(before)
        ):
            raise ValueError("runtime cache file is not regular")
        hasher = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(_COPY_CHUNK_SIZE), b""):
                hasher.update(chunk)
        after = path.lstat()
        if (
            not stat.S_ISREG(after.st_mode)
            or stat.S_ISLNK(after.st_mode)
            or cls._is_reparse(after)
            or int(after.st_size) != int(before.st_size)
        ):
            raise ValueError("runtime cache file changed during verification")
        return hasher.hexdigest()

    def _cached_response_auth_is_valid(self, manifest: dict, digest: str) -> bool:
        auth = manifest.get("response_auth")
        if not isinstance(auth, dict) or set(auth) != {
            "request_timestamp",
            "request_nonce",
            "response_signature",
        }:
            return False
        timestamp = str(auth.get("request_timestamp") or "")
        nonce = str(auth.get("request_nonce") or "").lower()
        signature = str(auth.get("response_signature") or "").lower()
        size = manifest.get("archive_size")
        if (
            not timestamp.isdigit()
            or len(timestamp) > 20
            or not _NONCE_RE.fullmatch(nonce)
            or not _SHA256_RE.fullmatch(signature)
            or not isinstance(size, int)
            or size <= 0
        ):
            return False
        try:
            secret = str(getattr(self._config().server, "secret_key", "") or "")
        except Exception:
            return False
        if not secret:
            return False
        payload = (
            f"RESPONSE\nGET\n{_DOWNLOAD_PATH}\n{timestamp}\n{nonce}\n"
            f"{digest}\n{size}"
        ).encode("utf-8")
        expected = hmac.new(
            secret.encode("utf-8"), payload, hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(signature, expected)

    def _cache_manifest_signature(self, manifest: dict) -> str:
        try:
            secret = str(getattr(self._config().server, "secret_key", "") or "")
        except Exception as exc:
            raise ValueError("client secret is unavailable") from exc
        if not secret:
            raise ValueError("client secret is unavailable")
        unsigned = dict(manifest)
        unsigned.pop("cache_signature", None)
        payload = b"CACHE\n" + self._canonical_json_bytes(unsigned)
        return hmac.new(
            secret.encode("utf-8"), payload, hashlib.sha256
        ).hexdigest()

    def _cache_manifest_signature_is_valid(self, manifest: dict) -> bool:
        received = str(manifest.get("cache_signature") or "").lower()
        if not _SHA256_RE.fullmatch(received):
            return False
        try:
            expected = self._cache_manifest_signature(manifest)
        except ValueError:
            return False
        return hmac.compare_digest(received, expected)

    def _runtime_in_dir(self, directory: Path, digest: str) -> Optional[str]:
        try:
            directory_stat = directory.lstat()
            if (
                not stat.S_ISDIR(directory_stat.st_mode)
                or stat.S_ISLNK(directory_stat.st_mode)
                or self._is_reparse(directory_stat)
                or directory.name != digest
                or not _SHA256_RE.fullmatch(digest)
            ):
                return None
            actual = self._collect_regular_files(directory)
            metadata_names = {_MARKER_NAME, _MANIFEST_NAME}
            if not metadata_names.issubset(actual):
                return None
            marker = (directory / _MARKER_NAME).read_text(encoding="ascii").strip()
            manifest = json.loads(
                (directory / _MANIFEST_NAME).read_text(encoding="utf-8")
            )
            if marker != digest or not isinstance(manifest, dict):
                return None
            if (
                manifest.get("version") != _MANIFEST_VERSION
                or manifest.get("archive_sha256") != digest
                or not isinstance(manifest.get("files"), list)
                or not self._cached_response_auth_is_valid(manifest, digest)
                or not self._cache_manifest_signature_is_valid(manifest)
            ):
                return None
            expected: dict[str, dict] = {}
            for record in manifest["files"]:
                if not isinstance(record, dict) or set(record) != {
                    "path",
                    "size",
                    "sha256",
                }:
                    return None
                relative = str(record.get("path") or "")
                if (
                    not relative
                    or "\\" in relative
                    or PurePosixPath(relative).is_absolute()
                    or any(part in ("", ".", "..") for part in relative.split("/"))
                    or relative in expected
                ):
                    return None
                expected[relative] = record
            archive_files = set(actual) - metadata_names
            if archive_files != set(expected):
                return None
            for relative, record in expected.items():
                path, file_stat = actual[relative]
                if (
                    not isinstance(record.get("size"), int)
                    or int(record["size"]) != int(file_stat.st_size)
                    or not _SHA256_RE.fullmatch(str(record.get("sha256") or ""))
                    or not hmac.compare_digest(
                        self._sha256_regular_file(path), str(record["sha256"])
                    )
                ):
                    return None
            mpv_relative = str(manifest.get("mpv_path") or "")
            if (
                mpv_relative not in expected
                or PurePosixPath(mpv_relative).name.lower() != "mpv.exe"
            ):
                return None
            return str(actual[mpv_relative][0])
        except (OSError, UnicodeError, ValueError, TypeError, json.JSONDecodeError):
            return None

    def _find_existing_runtime(self) -> Optional[str]:
        try:
            root_stat = self._cache_root.lstat()
            if (
                not stat.S_ISDIR(root_stat.st_mode)
                or stat.S_ISLNK(root_stat.st_mode)
                or self._is_reparse(root_stat)
            ):
                return None
            directories = list(self._cache_root.iterdir())
        except OSError:
            return None
        candidates = []
        for directory in directories:
            if not _SHA256_RE.fullmatch(directory.name):
                continue
            try:
                directory_stat = directory.lstat()
                if (
                    not stat.S_ISDIR(directory_stat.st_mode)
                    or stat.S_ISLNK(directory_stat.st_mode)
                    or self._is_reparse(directory_stat)
                ):
                    continue
                runtime = self._runtime_in_dir(directory, directory.name)
            except OSError:
                continue
            if runtime:
                try:
                    modified = directory.stat().st_mtime_ns
                except OSError:
                    modified = 0
                candidates.append((modified, runtime))
        return max(candidates)[1] if candidates else None
