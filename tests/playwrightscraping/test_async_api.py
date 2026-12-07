# SPDX-FileCopyrightText: Copyright (c) 2026 Yukihiko Shinoda
# SPDX-License-Identifier: MIT
"""Tests for async_api module."""

from __future__ import annotations

import json
import logging
import os
import re
from typing import TYPE_CHECKING

import pytest
from playwright.async_api import Error

from playwrightscraping.async_api import FirefoxScrapingBrowser
from playwrightscraping.async_api import ResponseChecker
from playwrightscraping.async_api import ScrapingBrowser
from playwrightscraping.async_api import _BrowserHandles
from playwrightscraping.async_api import _FirefoxHandles
from playwrightscraping.async_api import _PlaywrightHandles

if TYPE_CHECKING:
    from pathlib import Path
    from typing import Any

    from playwright.async_api import Browser
    from playwright.async_api import Route

HTML = '<html><body><p id="target">Hello</p></body></html>'
# Reason: The `.test` TLD is reserved and never resolves, and every request to it is fulfilled by `page.route()`:
# - RFC 2606 Reserved Top Level DNS Names, Section 2
#   https://www.rfc-editor.org/rfc/rfc2606.html#section-2
URL_API = "https://example.test/api/balance"


async def fulfill_json(route: Route) -> None:
    await route.fulfill(status=200, content_type="application/json", body=json.dumps({"balance": 12345}))


class BodyError(Exception):
    """The error raised in the body of `async with` to test the exit."""


async def raise_in_body(browser: ScrapingBrowser) -> None:
    async with browser:
        raise BodyError


async def enter_and_exit(browser: ScrapingBrowser) -> None:
    async with browser:
        pass


def is_closed(browser: ScrapingBrowser | _BrowserHandles) -> bool:
    assert browser.context.browser is not None
    return not browser.context.browser.is_connected()


async def enter_and_exit_handles(handles: _BrowserHandles) -> None:
    async with handles:
        pass


class InspectableHandles(_PlaywrightHandles):
    """Chromium handles that tell whether the browser is closed, even when the context wasn't created."""

    @property
    def is_browser_closed(self) -> bool:
        return self._browser is not None and not self._browser.is_connected()


class HarRecordingHandles(_PlaywrightHandles):
    """Chromium handles recording HAR, whose `context.close()` fails when the HAR path is a directory."""

    def __init__(self, har_path: Path) -> None:
        super().__init__()
        self._har_path = har_path

    def _build_context_options(self, browser: Browser) -> dict[str, Any]:
        return {**super()._build_context_options(browser), "record_har_path": self._har_path}


class InspectableFirefoxHandles(_FirefoxHandles):
    """Firefox handles that tell whether Xvfb is stopped."""

    @property
    def is_xvfb_stopped(self) -> bool:
        return self._xvfb is None or self._xvfb.returncode is not None


class HarRecordingFirefoxHandles(InspectableFirefoxHandles):
    """Firefox handles recording HAR, whose `context.close()` fails when the HAR path is a directory."""

    def __init__(self, har_path: Path) -> None:
        super().__init__(xvfb_display=":97")
        self._har_path = har_path

    def _build_context_options(self, browser: Browser) -> dict[str, Any]:
        return {**super()._build_context_options(browser), "record_har_path": self._har_path}


class TestScrapingBrowser:
    """Tests for ScrapingBrowser."""

    async def test_wait_for(self) -> None:
        async with ScrapingBrowser() as browser:
            await browser.page.set_content(HTML)
            locator = await browser.wait_for("#target", timeout=5)
            assert await locator.inner_text() == "Hello"

    async def test_hides_webdriver(self) -> None:
        async with ScrapingBrowser() as browser:
            await browser.page.goto("about:blank")
            assert await browser.page.evaluate("navigator.webdriver") is not True

    async def test_storage_state_saves_file(self, tmp_path: Path) -> None:
        path = tmp_path / "state.json"
        async with ScrapingBrowser() as browser:
            await browser.storage_state(path)
        assert "cookies" in json.loads(path.read_text())

    async def test_storage_state_loads_file(self, tmp_path: Path) -> None:
        path = tmp_path / "state.json"
        cookie = {"name": "session", "value": "v", "domain": "example.test", "path": "/"}
        path.write_text(json.dumps({"cookies": [cookie], "origins": []}))
        async with ScrapingBrowser(storage_state=path) as browser:
            cookies = await browser.context.cookies()
        assert [c["name"] for c in cookies] == ["session"]

    async def test_takes_screenshot_on_exit(self, tmp_path: Path) -> None:
        path = tmp_path / "final.png"
        async with ScrapingBrowser(take_screenshot=True, screenshot_path=str(path)) as browser:
            await browser.page.set_content(HTML)
        assert path.stat().st_size > 0

    async def test_screenshot_failure_keeps_body_error_and_closes(
        self,
        unwritable_screenshot_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """A failed screenshot after a failed body is logged with its traceback, without hiding the body's error."""
        browser = ScrapingBrowser(take_screenshot=True, screenshot_path=str(unwritable_screenshot_path))
        with pytest.raises(BodyError) as exc_info:
            await raise_in_body(browser)
        assert exc_info.value.__context__ is None
        warnings = [record for record in caplog.records if record.levelno == logging.WARNING]
        assert [record.getMessage() for record in warnings] == [
            f"Failed to take the screenshot on exit: {unwritable_screenshot_path}"
        ]
        assert warnings[0].exc_info is not None
        assert isinstance(warnings[0].exc_info[1], OSError)
        assert is_closed(browser)

    async def test_screenshot_failure_after_successful_body_raises_and_closes(
        self,
        unwritable_screenshot_path: Path,
    ) -> None:
        """A failed screenshot after a successful body is raised, after the handles are closed."""
        browser = ScrapingBrowser(take_screenshot=True, screenshot_path=str(unwritable_screenshot_path))
        with pytest.raises(OSError, match=re.escape(str(unwritable_screenshot_path))):
            await enter_and_exit(browser)
        assert is_closed(browser)

    async def test_context_raises_before_enter(self) -> None:
        with pytest.raises(RuntimeError):
            _ = ScrapingBrowser().context

    async def test_user_agent_follows_launched_browser_version(self) -> None:
        async with ScrapingBrowser() as browser:
            assert browser.context.browser is not None
            major = browser.context.browser.version.split(".")[0]
            user_agent = await browser.page.evaluate("navigator.userAgent")
        assert f"Chrome/{major}.0.0.0" in user_agent
        assert "Windows NT 10.0" in user_agent

    async def test_two_browsers_at_same_time(self) -> None:
        async with ScrapingBrowser() as browser1, ScrapingBrowser() as browser2:
            await browser1.page.set_content(HTML)
            await browser2.page.set_content(HTML)
            assert await (await browser1.wait_for("#target")).inner_text() == "Hello"
            assert await (await browser2.wait_for("#target")).inner_text() == "Hello"

    async def test_console_not_logged_by_default(self, caplog: pytest.LogCaptureFixture) -> None:
        caplog.set_level(logging.DEBUG)
        async with ScrapingBrowser() as browser:
            await browser.page.evaluate("console.log('secret value')")
        assert not any("secret value" in record.getMessage() for record in caplog.records)

    async def test_console_logged_at_given_level(self, caplog: pytest.LogCaptureFixture) -> None:
        caplog.set_level(logging.DEBUG)
        async with ScrapingBrowser(console_log_level=logging.INFO) as browser:
            await browser.page.evaluate("console.log('secret value')")
        assert [record.levelno for record in caplog.records if "secret value" in record.getMessage()] == [
            logging.INFO,
        ]

    @pytest.mark.skipif(not os.environ.get("DISPLAY"), reason="The headed browser requires a display")
    async def test_headed(self) -> None:
        async with ScrapingBrowser(headless=False) as browser:
            await browser.page.set_content(HTML)
            assert await (await browser.wait_for("#target", timeout=5)).inner_text() == "Hello"


@pytest.mark.xvfb
class TestFirefoxScrapingBrowser:
    """Tests for FirefoxScrapingBrowser."""

    async def test_wait_for(self) -> None:
        async with FirefoxScrapingBrowser() as browser:
            await browser.page.set_content(HTML)
            locator = await browser.wait_for("#target", timeout=5)
            assert await locator.inner_text() == "Hello"

    async def test_storage_state_saves_file(self, tmp_path: Path) -> None:
        path = tmp_path / "state.json"
        async with FirefoxScrapingBrowser() as browser:
            await browser.storage_state(path)
        assert "cookies" in json.loads(path.read_text())

    async def test_does_not_change_display_of_process(self) -> None:
        display = os.environ.get("DISPLAY")
        async with FirefoxScrapingBrowser(xvfb_display=":98"):
            assert os.environ.get("DISPLAY") == display


class TestBrowserHandles:
    """Tests for _BrowserHandles."""

    async def test_aexit_closes_browser_when_context_close_fails(self, unwritable_har_path: Path) -> None:
        handles = HarRecordingHandles(unwritable_har_path)
        with pytest.raises(Error, match="EISDIR"):
            await enter_and_exit_handles(handles)
        assert is_closed(handles)

    async def test_aenter_closes_browser_when_context_creation_fails(self, missing_storage_state_path: Path) -> None:
        handles = InspectableHandles(storage_state=missing_storage_state_path)
        with pytest.raises(Error, match="Error reading storage state"):
            await enter_and_exit_handles(handles)
        assert handles.is_browser_closed


@pytest.mark.xvfb
class TestFirefoxHandles:
    """Tests for _FirefoxHandles."""

    async def test_aexit_stops_xvfb_when_close_fails(self, unwritable_har_path: Path) -> None:
        handles = HarRecordingFirefoxHandles(unwritable_har_path)
        with pytest.raises(Error, match="EISDIR"):
            await enter_and_exit_handles(handles)
        assert is_closed(handles)
        assert handles.is_xvfb_stopped

    async def test_aenter_stops_xvfb_when_opening_fails(self, missing_storage_state_path: Path) -> None:
        handles = InspectableFirefoxHandles(storage_state=missing_storage_state_path, xvfb_display=":96")
        with pytest.raises(Error):
            await enter_and_exit_handles(handles)
        assert handles.is_xvfb_stopped


async def request_api(response_checker: ResponseChecker) -> None:
    async with ScrapingBrowser(response_checker=response_checker) as browser:
        await browser.page.route("https://example.test/**", fulfill_json)
        response = await browser.page.goto(URL_API)
        assert response is not None
        await response.finished()


class TestResponseChecker:
    """Tests for ResponseChecker."""

    async def test_log_response_without_body_by_default(self, caplog: pytest.LogCaptureFixture) -> None:
        caplog.set_level(logging.DEBUG)
        await request_api(ResponseChecker("/api/"))
        messages = [
            (record.levelno, record.getMessage()) for record in caplog.records if "[network]" in record.getMessage()
        ]
        assert messages == [(logging.DEBUG, f"[network] 200 {URL_API}")]

    async def test_log_response_with_body(self, caplog: pytest.LogCaptureFixture) -> None:
        caplog.set_level(logging.DEBUG)
        await request_api(ResponseChecker("/api/", log_level=logging.INFO, log_body=True))
        messages = [
            (record.levelno, record.getMessage()) for record in caplog.records if "[network]" in record.getMessage()
        ]
        assert messages == [
            (logging.INFO, f"[network] 200 {URL_API}"),
            (logging.INFO, "[network] body: {'balance': 12345}"),
        ]

    async def test_log_response_ignores_unmatched_key(self, caplog: pytest.LogCaptureFixture) -> None:
        caplog.set_level(logging.DEBUG)
        await request_api(ResponseChecker("/other/"))
        assert not any("[network]" in record.getMessage() for record in caplog.records)
