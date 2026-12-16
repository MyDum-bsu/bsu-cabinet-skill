"""Credential-free GET transport for the public catalog and timetable."""

from __future__ import annotations

import hashlib
import http.client as http
import os
import ssl
import sys
import tempfile
import time
import urllib.error
import urllib.request
from contextlib import AbstractContextManager
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

from .auth import state_dir

MAX_INDEX_BYTES = MAX_HTML_BYTES = 8 * 1024 * 1024
MAX_BOOK_BYTES = MAX_PDF_BYTES = 25 * 1024 * 1024
MAX_UNPACKED_BYTES = 256 * 1024 * 1024
TTL = {
    "schedule-index": 3600,
    "schedule-book": 21600,
    "elib-search": 1800,
    "elib-item": 86400,
    "elib-pdf": 86400,
}
_HOSTS = {
    "schedule": {"drive.google.com", "drive.usercontent.google.com"},
    "elib": {"elib.bsu.by"},
}
_LOOPBACK = {"127.0.0.1", "localhost", "::1"}
_REDIRECT = {301, 302, 303, 307, 308}
_TRANSIENT = {429, 502, 503, 504}
_TIMEOUT = 25
_HEADERS = {"User-Agent": "bsu-public/1", "Accept-Encoding": "identity"}


class DisallowedUrlError(ValueError):
    pass


class PayloadTooLarge(ValueError):
    pass


class FetchError(Exception):
    def __init__(self, status: int | None = None):
        self.status = status
        super().__init__(f"HTTP {status}" if status else "transport failure")


def _parse(url: str, code: str):
    try:
        p = urlsplit(url)
        host = f"[{p.hostname}]" if p.hostname == "::1" else p.hostname
        authority = f"{host}:{p.port}" if p.port is not None else host
        if (
            p.scheme in ("https", "http")
            and host
            and p.port != 0
            and p.netloc.lower() == authority
            and not url.startswith(" ")
            and not any(ord(c) < 32 or ord(c) == 127 for c in url)
        ):
            return p
    except (ValueError, UnicodeError):
        pass
    raise DisallowedUrlError(code)


def _origin(p):
    return p.scheme, p.hostname, p.port or (443 if p.scheme == "https" else 80)


def effective_url(kind: str, url: str) -> str:
    override = os.environ.get(f"BSU_PUBLIC_{kind.upper()}_BASE_URL")
    base = None
    if override is not None:
        base = _parse(override, "override-not-loopback")
        if base.hostname not in _LOOPBACK or base.path not in ("", "/") or base.query or base.fragment:
            raise DisallowedUrlError("override-not-loopback")
    p = _parse(url, "url-not-allowed")
    canonical = p.scheme == "https" and p.hostname in _HOSTS[kind] and p.port in (None, 443)
    if not canonical and (base is None or _origin(p) != _origin(base)):
        raise DisallowedUrlError("url-not-allowed")
    origin = base or p
    # DSpace can emit unescaped spaces and Cyrillic filenames alongside % escapes.
    safe = "/%:@!$&'()*+,;=-._~"
    return urlunsplit(
        (origin.scheme, origin.netloc, quote(p.path, safe=safe), quote(p.query, safe=safe + "?"), "")
    )


class _ManualRedirect(urllib.request.HTTPRedirectHandler):
    """Hand proxy redirects back to the same policy loop as direct requests."""

    def http_error_302(self, req, fp, code, msg, headers):
        return fp

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def _read(stream, limit: int) -> bytes:
    body = stream.read(limit + 1)
    if len(body) > limit:
        raise PayloadTooLarge
    return body


def _store(path: Path, blob: bytes) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    pending = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as tmp:
            pending = Path(tmp.name)
            os.chmod(pending, 0o600)
            tmp.write(blob)
        os.replace(pending, path)
    finally:
        if pending:
            pending.unlink(missing_ok=True)


class PublicHttpClient(AbstractContextManager):
    def __init__(self, kind: str, *, no_cache: bool = False):
        self.kind = kind
        self.no_cache = no_cache
        self._pool: dict[tuple, http.HTTPConnection] = {}
        self._last: dict[tuple, float] = {}
        self._warned = False
        self._tls = ssl.create_default_context()

    def __exit__(self, *args):
        self.close()

    def close(self):
        for connection in self._pool.values():
            connection.close()
        self._pool.clear()

    def _cache_path(self, url: str) -> Path | None:
        folder = (state_dir() / "cache" / "public").resolve(strict=False)
        if any((p / ".git").exists() for p in (folder, *folder.parents)):
            if not self._warned:
                print(
                    "bsu-public: cache disabled because BSU_STATE_DIR resolves inside a Git repository",
                    file=sys.stderr,
                )
                self._warned = True
            return None
        key = hashlib.sha256(f"{self.kind}:{url}".encode()).hexdigest()
        return folder / key

    def get(self, url: str, *, max_bytes: int, ttl: int) -> bytes:
        url = effective_url(self.kind, url)
        path = None
        try:
            path = self._cache_path(url)
            if (
                path
                and not self.no_cache
                and not path.is_symlink()
                and path.is_file()
                and 0 <= time.time() - path.stat().st_mtime < ttl
            ):
                with path.open("rb") as f:
                    return _read(f, max_bytes)
        except (OSError, RuntimeError):
            path = None
        blob = self._download(url, max_bytes)
        if path:
            try:
                if self._cache_path(url) == path:
                    _store(path, blob)
            except OSError:
                print("bsu-public: cache write failed", file=sys.stderr)
        return blob

    def _download(self, url: str, limit: int) -> bytes:
        for hop in range(6):
            url = effective_url(self.kind, url)
            code, location, blob = self._request(url, limit)
            if code == 200:
                return blob
            if code not in _REDIRECT or not location or hop == 5:
                raise FetchError(code)
            try:
                url = urljoin(url, location)
            except ValueError as exc:
                raise DisallowedUrlError("url-not-allowed") from exc
        raise FetchError()

    def _request(self, url: str, limit: int):
        p = urlsplit(url)
        origin = _origin(p)
        local = p.hostname in _LOOPBACK
        delays = (0.05, 0.1) if local else (2.0, 5.0)
        reconnected = False
        for attempt in range(3):
            if attempt:
                time.sleep(delays[attempt - 1])
            if not local:
                gap = 1.5 if self.kind == "elib" else 0.2
                if origin in self._last:
                    wait = self._last[origin] + gap - time.monotonic()
                    if wait > 0:
                        time.sleep(wait)
                self._last[origin] = time.monotonic()
            try:
                if not local and os.environ.get("BSU_USE_PROXY") == "1":
                    response = self._proxy(url)
                else:
                    response = self._direct(p, origin)
                with response:
                    code = response.status
                    location = response.headers.get("Location")
                    if code == 200:
                        try:
                            body = _read(response, limit)
                            if getattr(response, "length", None):
                                raise http.IncompleteRead(body, response.length)
                            return code, None, body
                        except PayloadTooLarge:
                            self._disconnect(origin)
                            raise
                    # Unread error/redirect bodies must never pollute the pool.
                    self._disconnect(origin)
                    if code not in _TRANSIENT or attempt == 2:
                        return code, location, b""
            except (OSError, http.HTTPException) as exc:
                self._disconnect(origin)
                if isinstance(exc, http.BadStatusLine):
                    if reconnected:
                        raise FetchError() from exc
                    reconnected = True
                if attempt == 2:
                    raise FetchError() from exc
        raise FetchError()

    def _disconnect(self, origin):
        conn = self._pool.pop(origin, None)
        if conn:
            conn.close()

    def _direct(self, p, origin):
        if origin not in self._pool:
            scheme, host, port = origin
            if scheme == "https":
                conn = http.HTTPSConnection(host, port, timeout=_TIMEOUT, context=self._tls)
            else:
                conn = http.HTTPConnection(host, port, timeout=_TIMEOUT)
            self._pool[origin] = conn
        conn = self._pool[origin]
        target = urlunsplit(("", "", p.path or "/", p.query, ""))
        conn.request("GET", target, headers=_HEADERS)
        return conn.getresponse()

    def _proxy(self, url):
        opener = urllib.request.build_opener(
            _ManualRedirect(), urllib.request.HTTPSHandler(context=self._tls)
        )
        try:
            return opener.open(urllib.request.Request(url, headers=_HEADERS), timeout=_TIMEOUT)
        except urllib.error.HTTPError as exc:
            return exc
