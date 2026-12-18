"""The default browser must fail loudly, never fabricate success."""

from __future__ import annotations

import asyncio
import builtins

import pytest

from ultron.browser import (
    BrowserAction,
    BrowserTool,
    MockBrowserSession,
    UnavailableBrowserSession,
    create_default_session,
)


def _block_playwright(monkeypatch):
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name.startswith("playwright"):
            raise ImportError("playwright blocked for test")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)


def test_missing_playwright_yields_unavailable_not_mock(monkeypatch):
    _block_playwright(monkeypatch)
    session = create_default_session()
    assert isinstance(session, UnavailableBrowserSession)
    assert not isinstance(session, MockBrowserSession)
    assert "Playwright" in session.unavailable_reason


def test_running_event_loop_yields_unavailable():
    async def probe():
        return create_default_session()

    session = asyncio.run(probe())
    assert isinstance(session, UnavailableBrowserSession)
    assert "event loop" in session.unavailable_reason


def test_unavailable_navigate_reports_failure():
    tool = BrowserTool(session=UnavailableBrowserSession("no browser here"))
    result = tool.navigate("https://example.com")
    assert result.success is False
    assert "no browser here" in result.error


@pytest.mark.parametrize(
    ("call", "action"),
    [
        (lambda t: t.read_page(), BrowserAction.READ),
        (lambda t: t.click_element("#x"), BrowserAction.CLICK),
        (lambda t: t.fill_form("#x", "v"), BrowserAction.FILL),
        (lambda t: t.take_screenshot(), BrowserAction.SCREENSHOT),
    ],
)
def test_unavailable_page_actions_never_succeed(call, action):
    tool = BrowserTool(session=UnavailableBrowserSession("no browser here"))
    result = call(tool)
    assert result.success is False
    assert result.action == action
    assert "Browser unavailable" in result.error
    assert "screenshot_data" not in str(result.data)
