"""Request-level security for the JARVIS HTTP API.

Threat model: the API runs on the user's machine and can drive the whole PC
(shell execution, file writes, input automation). Three attacks must fail:

1. A web page the user visits issues cross-origin requests to
   ``http://127.0.0.1:<port>`` (CSRF / wildcard CORS).
2. An attacker hostname is re-pointed at 127.0.0.1 (DNS rebinding), which makes
   those requests *same-origin* from the browser's point of view.
3. Another host on the LAN reaches the server when it is bound to 0.0.0.0.

Defences, all enforced server-side:

* every ``/api/*`` request needs a bearer token (constant-time compare);
* the ``Host`` header must be an IP literal or a known local name;
* a present ``Origin`` header must match the ``Host`` (same-origin only);
* ``Sec-Fetch-Site: cross-site`` is refused;
* no ``Access-Control-Allow-*`` headers are ever emitted.
"""

from __future__ import annotations

import hmac
import ipaddress
import os
import secrets
from typing import Any
from urllib.parse import urlparse

TOKEN_ENV = "ULTRON_API_TOKEN"
ALLOWED_HOSTS_ENV = "ULTRON_ALLOWED_HOSTS"
DISABLE_EXECUTE_ENV = "ULTRON_DISABLE_EXECUTE_API"

#: Meta tag name the UI reads the token from.
TOKEN_META_NAME = "jarvis-token"

_LOCAL_NAMES = frozenset({"localhost"})
# Only the live event stream may take the token in the query string, because
# the browser EventSource API cannot set request headers.
_QUERY_TOKEN_PATHS = frozenset({"/api/events"})
# Liveness probe for process supervisors; reveals nothing.
PUBLIC_API_PATHS = frozenset({"/api/health"})


def resolve_token(explicit: str | None = None) -> str:
    """Return the API token: explicit argument, then env var, else a fresh random one."""
    token = (explicit or os.environ.get(TOKEN_ENV, "")).strip()
    if token:
        return token
    return secrets.token_urlsafe(32)


def _split_host(host_header: str) -> str:
    """Strip the port from a ``Host`` header value (IPv6 aware)."""
    value = host_header.strip().lower()
    if value.startswith("["):
        end = value.find("]")
        return value[1:end] if end != -1 else value
    if value.count(":") == 1:
        return value.rsplit(":", 1)[0]
    return value


def _is_ip_literal(name: str) -> bool:
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


def extra_allowed_hosts() -> frozenset[str]:
    raw = os.environ.get(ALLOWED_HOSTS_ENV, "")
    return frozenset(h.strip().lower() for h in raw.split(",") if h.strip())


def host_allowed(host_header: str | None, extra: frozenset[str] = frozenset()) -> bool:
    """True when the Host header names this machine rather than an attacker domain.

    IP literals are always acceptable: DNS rebinding needs a *name* that a
    browser resolves, so an IP in the Host header cannot be a rebinding vector.
    """
    if not host_header:
        return False
    name = _split_host(host_header)
    if not name:
        return False
    return _is_ip_literal(name) or name in _LOCAL_NAMES or name in extra


def origin_allowed(origin: str | None, host_header: str | None) -> bool:
    """A present Origin must be the server's own origin. Absent Origin is fine."""
    if origin is None:
        return True
    if origin == "null" or not host_header:
        return False
    parsed = urlparse(origin)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    return parsed.netloc.lower() == host_header.strip().lower()


def extract_token(headers: Any, path: str, query: str) -> str:
    """Pull the presented token from headers (preferred) or the SSE query string."""
    auth = headers.get("Authorization", "") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    header_token = (headers.get("X-Jarvis-Token", "") or "").strip()
    if header_token:
        return header_token
    if path in _QUERY_TOKEN_PATHS:
        for part in query.split("&"):
            key, _, value = part.partition("=")
            if key == "token":
                return value
    return ""


def token_valid(presented: str, expected: str) -> bool:
    if not presented or not expected:
        return False
    return hmac.compare_digest(presented.encode(), expected.encode())


def inject_token_meta(html: bytes, token: str) -> bytes:
    """Embed the token in a served HTML page so the same-origin UI can authenticate."""
    tag = f'<meta name="{TOKEN_META_NAME}" content="{token}">'.encode()
    lowered = html.lower()
    idx = lowered.find(b"</head>")
    if idx == -1:
        return tag + html
    return html[:idx] + tag + html[idx:]


def execute_api_enabled() -> bool:
    return os.environ.get(DISABLE_EXECUTE_ENV, "").strip().lower() not in ("1", "true", "yes")
