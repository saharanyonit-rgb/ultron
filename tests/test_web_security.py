"""Regression tests for API authentication, CORS, Host/Origin checks and /api/execute."""

from __future__ import annotations

import threading
import time

import httpx
import pytest

from ultron import web_security
from ultron.web import JarvisAPI


@pytest.fixture
def server():
    srv = JarvisAPI(host="127.0.0.1", port=0, auth_token="test-token-123")
    srv._start_time = time.time()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield srv
    finally:
        srv.shutdown()
        srv.server_close()


def _url(srv: JarvisAPI, path: str) -> str:
    return f"http://127.0.0.1:{srv.server_address[1]}{path}"


def _bearer(token: str = "test-token-123") -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


class TestAuthentication:
    def test_api_requires_token(self, server):
        for path in ("/api/status", "/api/tools", "/api/memory", "/api/goals"):
            assert httpx.get(_url(server, path)).status_code == 401

    def test_wrong_token_rejected(self, server):
        r = httpx.get(_url(server, "/api/status"), headers=_bearer("nope"))
        assert r.status_code == 401

    def test_valid_token_accepted(self, server):
        r = httpx.get(_url(server, "/api/status"), headers=_bearer())
        assert r.status_code == 200

    def test_x_jarvis_token_header_accepted(self, server):
        r = httpx.get(_url(server, "/api/status"), headers={"X-Jarvis-Token": "test-token-123"})
        assert r.status_code == 200

    def test_mutating_verbs_require_token(self, server):
        assert httpx.post(_url(server, "/api/goals"), json={"description": "x"}).status_code == 401
        assert httpx.put(_url(server, "/api/notes/1"), json={}).status_code == 401
        assert httpx.delete(_url(server, "/api/notes/1")).status_code == 401

    def test_query_token_only_for_event_stream(self, server):
        # A token in the query string must NOT authenticate ordinary endpoints.
        r = httpx.get(_url(server, "/api/status?token=test-token-123"))
        assert r.status_code == 401

    def test_health_is_public_and_minimal(self, server):
        r = httpx.get(_url(server, "/api/health"))
        assert r.status_code == 200
        assert r.json() == {"status": "ok"}

    def test_static_ui_loads_without_token_and_embeds_it(self, server):
        r = httpx.get(_url(server, "/"))
        assert r.status_code == 200
        assert f'name="{web_security.TOKEN_META_NAME}" content="test-token-123"' in r.text


class TestCrossOriginAndRebinding:
    def test_no_cors_headers_ever(self, server):
        r = httpx.get(_url(server, "/api/status"), headers=_bearer())
        assert not any(h.lower().startswith("access-control-") for h in r.headers)

    def test_foreign_origin_rejected_even_with_token(self, server):
        r = httpx.get(
            _url(server, "/api/status"),
            headers={**_bearer(), "Origin": "http://evil.example"},
        )
        assert r.status_code == 403

    def test_same_origin_accepted(self, server):
        port = server.server_address[1]
        r = httpx.get(
            _url(server, "/api/status"),
            headers={**_bearer(), "Origin": f"http://127.0.0.1:{port}"},
        )
        assert r.status_code == 200

    def test_dns_rebinding_host_rejected(self, server):
        r = httpx.get(
            _url(server, "/api/status"), headers={**_bearer(), "Host": "rebind.evil.example"}
        )
        assert r.status_code == 403

    def test_rebinding_cannot_fetch_token_page(self, server):
        r = httpx.get(_url(server, "/"), headers={"Host": "rebind.evil.example"})
        assert r.status_code == 403
        assert "test-token-123" not in r.text

    def test_cross_site_fetch_metadata_rejected(self, server):
        r = httpx.get(
            _url(server, "/api/status"), headers={**_bearer(), "Sec-Fetch-Site": "cross-site"}
        )
        assert r.status_code == 403

    def test_preflight_not_granted(self, server):
        r = httpx.options(
            _url(server, "/api/execute"),
            headers={"Origin": "http://evil.example", "Access-Control-Request-Method": "POST"},
        )
        assert r.status_code == 403
        assert "access-control-allow-origin" not in r.headers


class TestExecuteEndpoint:
    def test_unauthenticated_execute_denied_and_does_not_run(self, server, tmp_path):
        marker = tmp_path / "pwned.txt"
        r = httpx.post(
            _url(server, "/api/execute"),
            json={"command": f'echo x> "{marker}"'},
            headers={"Origin": "http://evil.example"},
        )
        assert r.status_code in (401, 403)
        assert not marker.exists()

    def test_execute_can_be_disabled(self, server, monkeypatch):
        monkeypatch.setenv(web_security.DISABLE_EXECUTE_ENV, "1")
        r = httpx.post(_url(server, "/api/execute"), json={"command": "echo hi"}, headers=_bearer())
        assert r.status_code == 403

    def test_execute_rejects_non_string_command(self, server):
        r = httpx.post(
            _url(server, "/api/execute"), json={"command": ["echo", "hi"]}, headers=_bearer()
        )
        assert r.status_code == 400

    def test_execute_errors_do_not_leak_exception_text(self, server, monkeypatch):
        import ultron.tools.execute as ex

        def boom(self, **_):
            raise RuntimeError("secret-path-C:/Users/x")

        # Confirmation is covered in test_web_confirm_gate; here we test the error path.
        monkeypatch.setenv("ULTRON_WEB_CONFIRMATIONS", "false")
        monkeypatch.setattr(ex.ExecuteCommand, "run", boom)
        r = httpx.post(_url(server, "/api/execute"), json={"command": "echo hi"}, headers=_bearer())
        assert r.status_code == 500
        assert "secret-path" not in r.text


class TestHelpers:
    @pytest.mark.parametrize(
        ("host", "ok"),
        [
            ("127.0.0.1:8080", True),
            ("localhost:3000", True),
            ("[::1]:8080", True),
            ("192.168.1.20:8080", True),
            ("evil.example", False),
            ("evil.example:8080", False),
            ("", False),
            (None, False),
        ],
    )
    def test_host_allowed(self, host, ok):
        assert web_security.host_allowed(host) is ok

    def test_extra_allowed_hosts(self):
        assert web_security.host_allowed("jarvis.lan:80", frozenset({"jarvis.lan"}))

    @pytest.mark.parametrize(
        ("origin", "host", "ok"),
        [
            (None, "127.0.0.1:8080", True),
            ("http://127.0.0.1:8080", "127.0.0.1:8080", True),
            ("http://evil.example", "127.0.0.1:8080", False),
            ("null", "127.0.0.1:8080", False),
            ("http://127.0.0.1:9999", "127.0.0.1:8080", False),
        ],
    )
    def test_origin_allowed(self, origin, host, ok):
        assert web_security.origin_allowed(origin, host) is ok

    def test_resolve_token_env_and_random(self, monkeypatch):
        monkeypatch.setenv(web_security.TOKEN_ENV, "fixed-token")
        assert web_security.resolve_token() == "fixed-token"
        monkeypatch.delenv(web_security.TOKEN_ENV)
        a, b = web_security.resolve_token(), web_security.resolve_token()
        assert a != b
        assert len(a) >= 32

    def test_token_valid_is_strict(self):
        assert web_security.token_valid("abc", "abc")
        assert not web_security.token_valid("abd", "abc")
        assert not web_security.token_valid("", "")

    def test_inject_token_meta_without_head(self):
        assert b'content="tok"' in web_security.inject_token_meta(b"<p>x</p>", "tok")


class TestVisionRouteAndHead:
    def test_vision_get_is_405_and_costs_nothing(self, server):
        r = httpx.get(_url(server, "/api/vision/analyze"), headers=_bearer(), timeout=5)
        assert r.status_code == 405
        assert r.headers.get("Allow") == "POST"

    def test_vision_post_is_routed(self, server, monkeypatch):
        import ultron.tools.vision as vision

        class _Fake:
            def run(self, prompt, path=None):
                return {"description": "fake", "prompt": prompt}

        monkeypatch.setattr(vision, "VisionTool", _Fake)
        r = httpx.post(
            _url(server, "/api/vision/analyze"),
            headers=_bearer(),
            json={"prompt": "p"},
            timeout=5,
        )
        assert r.status_code == 200 and r.json()["description"] == "fake"

    def test_head_health_works_without_a_token(self, server):
        r = httpx.head(_url(server, "/api/health"), timeout=5)
        assert r.status_code == 200
        assert r.content == b""

    def test_head_elsewhere_needs_the_token(self, server):
        assert httpx.head(_url(server, "/api/status"), timeout=5).status_code == 401
