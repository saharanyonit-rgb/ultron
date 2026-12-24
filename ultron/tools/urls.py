"""V1 URL tool: open a URL in the default browser — cross-platform.

Uses NetworkSecurityGuard for consistent URL validation across the system.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from typing import Any
from urllib.parse import urlsplit

from ultron.network_security import NetworkSecurityGuard
from ultron.platform import is_windows
from ultron.risk import RiskLevel
from ultron.tools.base import Tool

# Module-level guard for URL validation (shared across instances)
_default_guard = NetworkSecurityGuard()

# A leading "name:" is a URL scheme unless what follows is a port number, so
# "javascript:alert(1)" and "mailto:x" are schemes but "localhost:3000/x" is not.
_SCHEME_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*):(?!\d+(?:[/?#]|$))")


class OpenUrl(Tool):
    name = "open_url"
    keywords = (
        "open url",
        "open website",
        "browse to",
        "open link",
        "go to website",
    )
    # Launches a browser window, so this mutates (declared below). LOW because
    # the effect is visible but trivially reversible (close the tab/window).
    risk = RiskLevel.LOW
    description = "Open a web URL in the default browser. Only http/https is allowed."
    parameters = {
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "Full URL, e.g. https://example.com."},
        },
        "required": ["url"],
    }
    output_schema = {
        "type": "object",
        "properties": {
            "opened": {"type": "string"},
        },
    }
    mutates = True

    def run(self, url: str = "", **kwargs: Any) -> dict[str, Any]:
        target_url = (
            url
            or kwargs.get("link")
            or kwargs.get("uri")
            or kwargs.get("target")
            or kwargs.get("url_address")
            or ""
        )
        if not target_url:
            return {"error": "Missing 'url' parameter"}

        target_url = target_url.strip()

        # Reject non-http/https schemes (file://, ftp://, javascript:, mailto:, data:...).
        # Schemes without "//" must be caught too, or "https://" gets prepended.
        match = _SCHEME_RE.match(target_url)
        if match and match.group(1).lower() not in ("http", "https"):
            scheme = match.group(1)
            return {"error": f"Unsupported URL scheme '{scheme}': only http/https is allowed"}

        if not match:
            target_url = "https://" + target_url

        try:
            parsed = urlsplit(target_url)
            parsed.port  # noqa: B018 - raises ValueError for a malformed port
        except ValueError as exc:
            return {"error": f"Invalid URL {target_url!r}: {exc}"}
        if not parsed.hostname:
            return {"error": f"Invalid URL {target_url!r}: no host"}

        # Use NetworkSecurityGuard for consistent validation
        verdict = _default_guard.validate_url(target_url)
        if not verdict.allowed:
            return {"error": f"URL blocked: {verdict.reason}"}

        if is_windows():
            # os.startfile hands the URL to the shell and returns at once.
            # Start-Process via a piped PowerShell used to hang for 30 s and
            # then raise when the browser was not already running, because
            # the new browser process inherited the output pipe.
            try:
                os.startfile(target_url)  # type: ignore[attr-defined]
            except OSError as exc:
                return {"error": f"failed to open URL: {exc}"}
        else:
            # Linux/Android: use xdg-open or am
            try:
                if sys.platform == "linux" and "/data/data/com.termux" in os.environ.get(
                    "PREFIX", ""
                ):
                    subprocess.run(
                        ["am", "start", "-a", "android.intent.action.VIEW", "-d", target_url],
                        timeout=10,
                        capture_output=True,
                    )
                else:
                    subprocess.run(["xdg-open", target_url], timeout=10, capture_output=True)
            except Exception as e:
                return {"error": f"failed to open URL: {e}"}

        return {"opened": target_url}
