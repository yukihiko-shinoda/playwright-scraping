# SPDX-FileCopyrightText: Copyright (c) 2026 Yukihiko Shinoda
# SPDX-License-Identifier: MIT
"""The module about asynchronous browser."""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
from abc import ABC
from abc import abstractmethod
from logging import getLogger
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any
from typing import Protocol
from typing import Self

from playwright.async_api import async_playwright

from playwrightscraping.api_common import LaunchArguments

if TYPE_CHECKING:
    from collections.abc import Awaitable
    from collections.abc import Callable
    from types import TracebackType

    from playwright.async_api import Browser
    from playwright.async_api import BrowserContext
    from playwright.async_api import ConsoleMessage
    from playwright.async_api import Locator
    from playwright.async_api import Page
    from playwright.async_api import Playwright
    from playwright.async_api import Response

_JS_DIR = Path(__file__).parent / "js"


__all__ = [
    "FirefoxScrapingBrowser",
    "ResponseChecker",
    "ScrapingBrowser",
    "ScrapingBrowserProtocol",
]


class ScrapingBrowserProtocol(Protocol):
    """Browser interface that page objects depend on, satisfied by both Chromium and Firefox browsers."""

    @property
    def context(self) -> BrowserContext: ...

    @property
    def page(self) -> Page: ...

    # Reason: The `timeout` isn't a hand-made timeout but forwarded to Playwright's native timeout as-is:
    # - async-function-with-timeout (ASYNC109) | Ruff
    #   https://docs.astral.sh/ruff/rules/async-function-with-timeout/
    # - Locator | Playwright Python
    #   https://playwright.dev/python/docs/api/class-locator#locator-wait-for
    async def wait_for(self, selector: str, *, timeout: float | None = None) -> Locator: ...  # noqa: ASYNC109

    async def storage_state(self, path: Path) -> None: ...


class _BrowserHandles(ABC):
    """Own the Playwright, browser, context, and first page, and close them in reverse order.

    Subclasses decide how to launch the browser and how to prepare the context and the page.
    """

    def __init__(self) -> None:
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None

    async def __aenter__(self) -> Self:
        """Start Playwright, launch browser, and create context and first page."""
        self._playwright = await async_playwright().start()
        self._browser = await self._launch(self._playwright)
        self._context = await self._browser.new_context(**self._build_context_options(self._browser))
        await self._prepare_context(self._context)
        self._page = await self._context.new_page()
        await self._prepare_page(self._context, self._page)
        return self

    async def __aexit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc_value: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        """Close context, browser, and stop Playwright if open."""
        if self._context:
            await self._context.close()
        if self._browser:
            await self._browser.close()
        if self._playwright:
            await self._playwright.stop()

    @abstractmethod
    async def _launch(self, playwright: Playwright) -> Browser: ...

    @abstractmethod
    def _build_context_options(self, browser: Browser) -> dict[str, Any]: ...

    @abstractmethod
    async def _prepare_context(self, context: BrowserContext) -> None:
        """Prepare the context before the first page is created."""

    @abstractmethod
    async def _prepare_page(self, context: BrowserContext, page: Page) -> None:
        """Prepare the first page after it is created."""

    async def screenshot(self, path: str) -> None:
        """Save a screenshot of the current page to the given path."""
        if self._page:
            await self._page.screenshot(path=path)

    async def save_storage_state(self, path: Path) -> None:
        """Persist the browser context storage state to a file."""
        await self.context.storage_state(path=path)

    @property
    def context(self) -> BrowserContext:
        """Return the context, raising RuntimeError if not initialized."""
        if self._context is None:
            msg = "Browser context is not initialized. Use async context manager."
            raise RuntimeError(msg)
        return self._context

    @property
    def page(self) -> Page:
        """Return the page, raising RuntimeError if not initialized."""
        if self._page is None:
            msg = "Browser page is not initialized. Use async context manager."
            raise RuntimeError(msg)
        return self._page


class _PlaywrightHandles(_BrowserHandles):
    def __init__(self, *, is_economizing: bool = False, storage_state: Path | None = None) -> None:
        super().__init__()
        self.args = LaunchArguments(is_economizing=is_economizing, storage_state=storage_state)

    async def _launch(self, playwright: Playwright) -> Browser:
        return await playwright.chromium.launch(args=self.args.browser_args)

    def _build_context_options(self, _browser: Browser) -> dict[str, Any]:
        return self.args.context_options

    async def _prepare_context(self, _context: BrowserContext) -> None:
        return

    async def _prepare_page(self, context: BrowserContext, page: Page) -> None:
        await self.enable_virtual_authenticator(context, page)

    @staticmethod
    async def enable_virtual_authenticator(context: BrowserContext, page: Page) -> None:
        """Enable a virtual authenticator for WebAuthn testing."""
        cdp = await context.new_cdp_session(page)
        await cdp.send("WebAuthn.enable", {"enableUI": True})
        await cdp.send(
            "WebAuthn.addVirtualAuthenticator",
            {
                "options": {
                    "protocol": "ctap2",
                    "transport": "internal",
                    "hasResidentKey": True,
                    "hasUserVerification": True,
                    "isUserVerified": True,
                    "automaticPresenceSimulation": True,
                },
            },
        )

    async def add_init_script(self, script: str) -> None:
        """Add a JavaScript init script to every new page in the context."""
        await self.context.add_init_script(script)

    def on_console(self, handler: Callable[[ConsoleMessage], Awaitable[None] | None]) -> None:
        """Register a console event handler on the current page."""
        self.page.on("console", handler)

    def on_response(self, handler: Callable[[Response], Awaitable[None] | None]) -> None:
        """Register a response event handler on the current page."""
        self.page.on("response", handler)


_WEBDRIVER_HIDE_SCRIPT = (_JS_DIR / "navigator-webdriver-hide.js").read_text()
_AKAMAI_FORM_DELAY_INIT = (_JS_DIR / "akamai-form-submit-delay-init.js").read_text()
_AKAMAI_LINUX_MACOS_SPOOF_INIT = (_JS_DIR / "akamai-linux-macos-spoof.js").read_text()


def _system_firefox_executable() -> str | None:
    """Return the installed Firefox binary path on macOS, or None to use Playwright's bundled build.

    Akamai Bot Manager fingerprints the TLS ClientHello.  Playwright's bundled Firefox has a non-standard fingerprint
    that Akamai blocks for authenticated paths.  The release Firefox from mozilla.org has an allowlisted fingerprint.
    """
    if sys.platform == "darwin":
        path = "/Applications/Firefox.app/Contents/MacOS/firefox"
        if Path(path).exists():
            return path
    return None


class _FirefoxHandles(_BrowserHandles):
    def __init__(self, *, storage_state: Path | None = None) -> None:
        super().__init__()
        self._storage_state = storage_state
        self._xvfb: asyncio.subprocess.Process | None = None

    async def __aenter__(self) -> Self:
        if sys.platform != "darwin":
            self._xvfb = await asyncio.create_subprocess_exec(
                "/usr/bin/Xvfb",
                ":99",
                "-screen",
                "0",
                "1440x900x24",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            os.environ["DISPLAY"] = ":99"
        return await super().__aenter__()

    async def __aexit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc_value: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        await super().__aexit__(_exc_type, _exc_value, _traceback)
        await self._stop_xvfb()

    async def _launch(self, playwright: Playwright) -> Browser:
        return await playwright.firefox.launch(
            # Use Playwright's bundled Firefox rather than system Firefox.
            # System Firefox crashes on launch (GPU Helper fails to connect to
            # com.apple.hiservices-xpcservice) after being manually opened and closed.
            # Playwright's bundled Firefox is built for this use case and avoids the issue.
            # On macOS, it uses the same NSS/TLS stack so the TLS fingerprint still passes
            # Akamai's allowlist check (the requirement is macOS host, not system Firefox).
            headless=False,  # headless=True is also blocked by Akamai even with system Firefox
            firefox_user_prefs={
                # This preference has no effect — Playwright overrides it at runtime
                # regardless.  The actual fix is the prototype-level patch in
                # akamai-form-submit-delay-init.js.  Kept as belt-and-suspenders intent.
                "dom.webdriver.enabled": False,
            },
        )

    def _build_context_options(self, browser: Browser) -> dict[str, Any]:
        context_options: dict[str, Any] = {"accept_downloads": True}
        if self._storage_state is not None:
            context_options["storage_state"] = self._storage_state
        if sys.platform != "darwin":
            # Spoof macOS Firefox profile so Akamai's JS sensor does not detect Linux signals.
            # Derive the Firefox major version from the running browser to stay in sync with Playwright.
            ff_major = browser.version.split(".")[0]
            context_options["user_agent"] = (
                f"Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:{ff_major}.0) Gecko/20100101 Firefox/{ff_major}.0"
            )
            # Viewport matches the Xvfb display (1440x900) and the JS-patched screen.width/height.
            # Playwright's default 1280px viewport creates a detectable innerWidth ≠ screen.width gap.
            context_options["viewport"] = {"width": 1440, "height": 900}
            # locale sets navigator.language; without it Firefox returns undefined on Linux.
            context_options["locale"] = "en-US"
        return context_options

    async def _prepare_context(self, context: BrowserContext) -> None:
        if sys.platform != "darwin":
            # Spoof macOS canvas/WebGL/audio/navigator signals; real macOS already passes Akamai as-is.
            await context.add_init_script(_AKAMAI_LINUX_MACOS_SPOOF_INIT)
        # Hide navigator.webdriver and delay form submit until Akamai's sensor POST completes.
        await context.add_init_script(_AKAMAI_FORM_DELAY_INIT)

    async def _prepare_page(self, _context: BrowserContext, _page: Page) -> None:
        return

    async def _stop_xvfb(self) -> None:
        if self._xvfb:
            if self._xvfb.returncode is None:
                self._xvfb.terminate()
            await self._xvfb.wait()


class _BaseScrapingBrowser[HandlesT: _BrowserHandles]:
    """Async context manager that exposes the context and page of the handles to page objects."""

    def __init__(self, handles: HandlesT, *, take_screenshot: bool, screenshot_path: str) -> None:
        self._handles = handles
        self._take_screenshot = take_screenshot
        self._screenshot_path = screenshot_path
        self.logger = getLogger(__name__)

    async def __aenter__(self) -> Self:
        await self._handles.__aenter__()
        return self

    async def __aexit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc_value: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        if self._take_screenshot:
            await self._handles.screenshot(path=self._screenshot_path)
        await self._handles.__aexit__(_exc_type, _exc_value, _traceback)

    @property
    def context(self) -> BrowserContext:
        return self._handles.context

    @property
    def page(self) -> Page:
        return self._handles.page

    async def storage_state(self, path: Path) -> None:
        await self._handles.save_storage_state(path)

    # Reason: The `timeout` isn't a hand-made timeout but forwarded to Playwright's native timeout as-is:
    # - async-function-with-timeout (ASYNC109) | Ruff
    #   https://docs.astral.sh/ruff/rules/async-function-with-timeout/
    # - Locator | Playwright Python
    #   https://playwright.dev/python/docs/api/class-locator#locator-wait-for
    async def wait_for(self, selector: str, *, timeout: float | None = None) -> Locator:  # noqa: ASYNC109
        """Wait for an element to be present and return its locator."""
        locator = self.page.locator(selector).first
        if timeout is not None:
            await locator.wait_for(state="attached", timeout=timeout * 1000)
        else:
            await locator.wait_for(state="attached")
        return locator


class FirefoxScrapingBrowser(_BaseScrapingBrowser[_FirefoxHandles]):
    """Async context manager for a headless Firefox browser.

    Use instead of ScrapingBrowser for sites that block Chromium via HTTP/2 fingerprinting.
    """

    def __init__(
        self,
        *,
        storage_state: Path | None = None,
        take_screenshot: bool = False,
        screenshot_path: str = "final_state.png",
    ) -> None:
        super().__init__(
            _FirefoxHandles(storage_state=storage_state),
            take_screenshot=take_screenshot,
            screenshot_path=screenshot_path,
        )


class ResponseChecker:
    """Logs network responses whose URL contains a configured key fragment."""

    def __init__(self, key: str) -> None:
        self.logger = getLogger(__name__)
        self.key = key

    async def log_response(self, response: Response) -> None:
        """Log the JSON body of matching non-static responses."""
        url = response.url
        if self.key in url and not url.endswith((".js", ".css", ".png", ".svg", ".woff2")):
            with contextlib.suppress(Exception):
                body = await response.json()
                self.logger.info("[network] %s %s", response.status, url)
                self.logger.info("[network] body: %s", body)


class ScrapingBrowser(_BaseScrapingBrowser[_PlaywrightHandles]):
    """Async context manager for a headless Chromium browser."""

    def __init__(
        self,
        *,
        is_economizing: bool = False,
        storage_state: Path | None = None,
        response_checker: ResponseChecker | None = None,
        take_screenshot: bool = False,
        screenshot_path: str = "final_state.png",
    ) -> None:
        super().__init__(
            _PlaywrightHandles(is_economizing=is_economizing, storage_state=storage_state),
            take_screenshot=take_screenshot,
            screenshot_path=screenshot_path,
        )
        self._response_checker = response_checker

    async def __aenter__(self) -> Self:
        await super().__aenter__()
        await self.enable_log_virtual_authenticator()
        return self

    async def enable_log_virtual_authenticator(self) -> None:
        """Enable logging of WebAuthn virtual authenticator usage and hide webdriver property for anti-bot evasion."""
        await self._handles.add_init_script(_WEBDRIVER_HIDE_SCRIPT)
        self._handles.on_console(lambda msg: self.logger.info("[browser:%s] %s", msg.type, msg.text))
        if self._response_checker:
            self._handles.on_response(self._response_checker.log_response)
