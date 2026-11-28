"""Security middleware, auth helpers, rate limiting, and sanitized error handlers."""

from __future__ import annotations

import hmac
import math
import os
import threading
import time
from collections import deque
from typing import Any

from fastapi import HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader

SINGLE_BODY_LIMIT = 256 * 1024
BATCH_BODY_LIMIT = 512 * 1024
DOCS_PATHS = frozenset({"/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"})
NO_STORE_EXACT = frozenset({"/demo", "/demo/drift", "/health", "/ready"})

STRICT_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; "
    "img-src 'self' data:; connect-src 'self'; font-src 'self'; "
    "object-src 'none'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
)
DOCS_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "worker-src 'self' blob:; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com https://cdn.jsdelivr.net; "
    "img-src 'self' data: https://fastapi.tiangolo.com https://cdn.redoc.ly; "
    "connect-src 'self'; "
    "object-src 'none'; frame-ancestors 'none'; base-uri 'self'"
)
EVIDENTLY_CSP = (
    "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; img-src data: blob:; font-src data:; frame-ancestors 'none'"
)

OWASP_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"strict-transport-security", b"max-age=31536000; includeSubDomains"),
    (b"x-frame-options", b"DENY"),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"strict-origin-when-cross-origin"),
    (
        b"permissions-policy",
        b"accelerometer=(), camera=(), geolocation=(), gyroscope=(), "
        b"magnetometer=(), microphone=(), payment=(), usb=()",
    ),
    (b"server", b"kkbox-api"),
)

api_key_scheme = APIKeyHeader(name="X-API-Key", auto_error=False)


def get_allowed_origins() -> list[str]:
    raw = os.getenv(
        "ALLOWED_ORIGINS",
        "https://kkboxchurnuit26.eastasia.cloudapp.azure.com,"
        "http://127.0.0.1:8000,http://localhost:8000",
    )
    return [item.strip() for item in raw.split(",") if item.strip()]


def require_api_key(value: str | None) -> None:
    configured = os.getenv("KKBOX_API_KEY")
    if not configured:
        raise HTTPException(status_code=503, detail="API secret is not configured")
    if not value or not hmac.compare_digest(value, configured):
        raise HTTPException(status_code=401, detail="Invalid API key")


def require_admin_api_key(value: str | None) -> None:
    configured = os.getenv("KKBOX_ADMIN_API_KEY")
    if not configured:
        raise HTTPException(status_code=503, detail="Admin API secret is not configured")
    if not value or not hmac.compare_digest(value, configured):
        raise HTTPException(status_code=401, detail="Invalid admin API key")


class SlidingWindowRateLimiter:
    """Thread-safe in-process sliding window rate limiter keyed by client IP."""

    def __init__(self, window_seconds: float = 60.0) -> None:
        self._window = window_seconds
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = {}

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()

    def check(self, client_key: str) -> tuple[bool, int]:
        limit_raw = os.getenv("KKBOX_RATE_LIMIT_PER_MIN", "60").strip()
        try:
            limit = int(limit_raw)
        except ValueError:
            limit = 60
        if limit <= 0:
            return True, 0
        now = time.monotonic()
        cutoff = now - self._window
        with self._lock:
            if len(self._buckets) > 4096:
                stale = [k for k, q in self._buckets.items() if not q or q[-1] <= cutoff]
                for key in stale:
                    del self._buckets[key]
            bucket = self._buckets.setdefault(client_key, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                retry_after = max(1, int(math.ceil(self._window - (now - bucket[0]))))
                return False, retry_after
            bucket.append(now)
            return True, 0


rate_limiter = SlidingWindowRateLimiter()


def reset_rate_limiter() -> None:
    rate_limiter.reset()


def _header_map(scope: dict[str, Any]) -> dict[bytes, bytes]:
    return {key.lower(): val for key, val in scope.get("headers", [])}


def _trusted_proxy_ips() -> set[str]:
    raw = os.getenv("TRUSTED_PROXY_IPS", "127.0.0.1,::1")
    return {item.strip() for item in raw.split(",") if item.strip()}


def _client_ip(scope: dict[str, Any], headers: dict[bytes, bytes]) -> str:
    client = scope.get("client")
    peer = str(client[0]) if client else "unknown"
    if peer in _trusted_proxy_ips():
        forwarded = headers.get(b"x-forwarded-for")
        if forwarded:
            parts = [
                part.strip()
                for part in forwarded.decode("latin-1", errors="ignore").split(",")
                if part.strip()
            ]
            if parts:
                return parts[-1]
    return peer


def _normalize_path(path: str) -> str:
    stripped = path.rstrip("/")
    return stripped or "/"


def _security_headers_for_path(path: str) -> list[tuple[bytes, bytes]]:
    norm = _normalize_path(path)
    docs_enabled = os.getenv("DISABLE_API_DOCS") != "1"
    if norm == "/demo/drift/evidently":
        csp = EVIDENTLY_CSP
    elif docs_enabled and norm in DOCS_PATHS:
        csp = DOCS_CSP
    else:
        csp = STRICT_CSP
    extra = list(OWASP_HEADERS) + [(b"content-security-policy", csp.encode("ascii"))]
    if norm.startswith("/v1/") or norm in NO_STORE_EXACT:
        extra.append((b"cache-control", b"no-store"))
    return extra


def _inject_headers(
    original: list[tuple[bytes, bytes]], extra: list[tuple[bytes, bytes]]
) -> list[tuple[bytes, bytes]]:
    override_keys = {key for key, _ in extra}
    kept = [(k, v) for k, v in original if k.lower() not in override_keys]
    return kept + extra


async def _send_json(
    scope: dict[str, Any],
    receive: Any,
    send: Any,
    path: str,
    status: int,
    detail: str,
    extra_headers: dict[str, str] | None = None,
) -> None:
    response = JSONResponse(status_code=status, content={"detail": detail})
    for key, val in _security_headers_for_path(path):
        response.headers[key.decode("ascii")] = val.decode("ascii")
    if extra_headers:
        for key, val in extra_headers.items():
            response.headers[key] = val
    await response(scope, receive, send)


class SecurityHeadersMiddleware:
    """Outer ASGI middleware enforcing DISABLE_API_DOCS and OWASP headers on all responses."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if os.getenv("DISABLE_API_DOCS") == "1" and _normalize_path(path) in DOCS_PATHS:
            await _send_json(scope, receive, send, path, 404, "Not Found")
            return

        sec_headers = _security_headers_for_path(path)

        async def send_with_headers(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                message = {
                    **message,
                    "headers": _inject_headers(list(message.get("headers", [])), sec_headers),
                }
            await send(message)

        await self.app(scope, receive, send_with_headers)


class RequestGuardMiddleware:
    """Inner ASGI middleware enforcing pre-body rate limit, auth, content-type, and body caps."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        norm_path = _normalize_path(path)
        method = scope.get("method", "GET").upper()
        headers = _header_map(scope)

        replay_receive = receive
        if method == "POST" and norm_path.startswith("/v1/"):
            allowed, retry_after = rate_limiter.check(_client_ip(scope, headers))
            if not allowed:
                await _send_json(
                    scope, receive, send, path, 429, "Rate limit exceeded",
                    extra_headers={"Retry-After": str(retry_after)},
                )
                return

            api_key = headers.get(b"x-api-key", b"").decode("latin-1", errors="ignore") or None
            try:
                if norm_path == "/v1/model/reload":
                    require_admin_api_key(api_key)
                else:
                    require_api_key(api_key)
            except HTTPException as exc:
                await _send_json(scope, receive, send, path, exc.status_code, str(exc.detail))
                return

            if norm_path != "/v1/model/reload":
                media_type = (
                    headers.get(b"content-type", b"")
                    .decode("latin-1", errors="ignore")
                    .split(";", 1)[0]
                    .strip()
                    .lower()
                )
                if media_type != "application/json":
                    await _send_json(
                        scope, receive, send, path, 415,
                        "Content-Type must be application/json",
                    )
                    return

            limit = BATCH_BODY_LIMIT if norm_path == "/v1/predictions/batch" else SINGLE_BODY_LIMIT
            content_len = headers.get(b"content-length")
            if content_len is not None:
                try:
                    declared = int(content_len.decode("ascii"))
                except ValueError:
                    await _send_json(scope, receive, send, path, 400, "Invalid Content-Length header")
                    return
                if declared < 0:
                    await _send_json(scope, receive, send, path, 400, "Invalid Content-Length header")
                    return
                if declared > limit:
                    await _send_json(scope, receive, send, path, 413, "Request body exceeds size limit")
                    return

            chunks: list[bytes] = []
            total_bytes = 0
            while True:
                message = await receive()
                msg_type = message.get("type")
                if msg_type == "http.disconnect":
                    return
                if msg_type != "http.request":
                    break
                chunk = message.get("body", b"")
                total_bytes += len(chunk)
                if total_bytes > limit:
                    await _send_json(scope, receive, send, path, 413, "Request body exceeds size limit")
                    return
                chunks.append(chunk)
                if not message.get("more_body", False):
                    break

            full_body = b"".join(chunks)
            sent_body = False

            async def _replay() -> dict[str, Any]:
                nonlocal sent_body
                if not sent_body:
                    sent_body = True
                    return {"type": "http.request", "body": full_body, "more_body": False}
                return {"type": "http.request", "body": b"", "more_body": False}

            replay_receive = _replay

        await self.app(scope, replay_receive, send)


KKBoxSecurityMiddleware = RequestGuardMiddleware


async def validation_exception_handler(
    _request: Request, exc: RequestValidationError
) -> JSONResponse:
    """Return compact 422 errors without echoing raw request payloads."""
    sanitized: list[dict[str, Any]] = []
    raw_errors = exc.errors()
    for err in raw_errors[:20]:
        msg = str(err.get("msg", "Invalid input"))
        if msg.startswith("Value error, "):
            msg = msg[len("Value error, "):]
        if len(msg) > 200:
            msg = msg[:197] + "..."
        sanitized.append({
            "type": err.get("type", "value_error"),
            "loc": list(err.get("loc", ())),
            "msg": msg,
        })
    if len(raw_errors) > 20:
        sanitized.append({
            "type": "truncated",
            "loc": [],
            "msg": f"{len(raw_errors) - 20} additional validation errors omitted",
        })
    return JSONResponse(status_code=422, content={"detail": sanitized})
