# SPDX-FileCopyrightText: Copyright (c) 2026 Yukihiko Shinoda
# SPDX-License-Identifier: MIT
"""Tests for async_api module."""

from __future__ import annotations

import json
import logging
import os
from typing import TYPE_CHECKING

import pytest

from playwrightscraping.async_api import FirefoxScrapingBrowser
from playwrightscraping.async_api import ResponseChecker
from playwrightscraping.async_api import ScrapingBrowser

if TYPE_CHECKING:
    from pathlib import Path

    from playwright.async_api import Route

HTML = '<html><body><p id="target">Hello</p></body></html>'
# Reason: The `.test` TLD is reserved and never resolves, and every request to it is fulfilled by `page.route()`:
# - RFC 2606 Reserved Top Level DNS Names, Section 2
#   https://www.rfc-editor.org/rfc/rfc2606.html#section-2
URL_API = "https://example.test/api/balance"


async def fulfill_json(route: Route) -> None:
    await route.fulfill(status=200, content_type="application/json", body=json.dumps({"balance": 12345}))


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
