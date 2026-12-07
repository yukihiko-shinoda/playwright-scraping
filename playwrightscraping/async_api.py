# SPDX-FileCopyrightText: Copyright (c) 2026 Yukihiko Shinoda
# SPDX-License-Identifier: MIT
"""The module about asynchronous browser."""

from __future__ import annotations

import asyncio
import contextlib
import logging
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

from playwrightscraping.api_common import DEFAULT_REMOTE_DEBUGGING_PORT
from playwrightscraping.api_common import LaunchArguments

if TYPE_CHECKING:
    from collections.abc import Awaitable
    from collections.abc import Callable
    from collections.abc import Iterator
    from types import TracebackType

    from playwright.async_api import Browser
    from playwright.async_api import BrowserContext
    from playwright.async_api import ConsoleMessage
    from playwright.async_api import Locator
    from playwright.async_api import Page
    from playwright.async_api import Playwright
    from playwright.async_api import Response

_JS_DIR = Path(__file__).parent / "js"
_logger = getLogger(__name__)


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


@contextlib.contextmanager
def _log_failure(message: str, *args: object) -> Iterator[None]:
    """Log an exception raised in the block as a warning with its traceback, instead of raising it.

    Used for a best-effort step taken while another exception is propagating, so that a failure of the step doesn't
    replace that exception.
    """
    try:
        yield
    # Reason: A failure of any type in the best-effort step would replace the exception being propagated, which
    # Playwright hides further by re-raising with `from None`, so every Exception is logged instead of narrowed:
    # - broad-exception-caught / W0718 | Pylint
    #   https://pylint.readthedocs.io/en/stable/user_guide/messages/warning/broad-exception-caught.html
    # - Built-in Exceptions: Exception context | Python
    #   https://docs.python.org/3/library/exceptions.html#exception-context
    except Exception:  # pylint: disable=broad-exception-caught
        _logger.warning(message, *args, exc_info=True)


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
        """Start Playwright, launch browser, and create context and first page.

        If any step fails, close what was already opened before raising, since `async with` doesn't call `__aexit__`
        when `__aenter__` raises. `self.__aexit__` is used so that subclasses close their own resources as well.
        """
        try:
            self._playwright = await async_playwright().start()
            self._browser = await self._launch(self._playwright)
            self._context = await self._browser.new_context(**self._build_context_options(self._browser))
            await self._prepare_context(self._context)
            self._page = await self._context.new_page()
            await self._prepare_page(self._context, self._page)
        except BaseException:
            with _log_failure("Failed to close the browser after failing to open it"):
                await self.__aexit__(None, None, None)
            raise
        return self

    async def __aexit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc_value: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        """Close context, browser, and stop Playwright if open.

        Each step runs even when an earlier one fails, so that a failed `context.close()` doesn't leave the browser
        process and Playwright running. The callbacks run in reverse order of registration.
        """
        # The stack is assigned before `async with` because, when `async with` directly follows the docstring,
        # docformatter inserts a blank line after the docstring, which Ruff D202 then removes, on every lint run.
        stack = contextlib.AsyncExitStack()
        async with stack:
            if self._playwright:
                stack.push_async_callback(self._playwright.stop)
            if self._browser:
                stack.push_async_callback(self._browser.close)
            if self._context:
                stack.push_async_callback(self._context.close)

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
    def __init__(
        self,
        *,
        is_economizing: bool = False,
        storage_state: Path | None = None,
        remote_debugging_port: int | None = DEFAULT_REMOTE_DEBUGGING_PORT,
        headless: bool = True,
    ) -> None:
        super().__init__()
        self.headless = headless
        self.args = LaunchArguments(
            is_economizing=is_economizing,
            storage_state=storage_state,
            remote_debugging_port=remote_debugging_port,
        )

    async def _launch(self, playwright: Playwright) -> Browser:
        return await playwright.chromium.launch(args=self.args.browser_args, headless=self.headless)

    def _build_context_options(self, browser: Browser) -> dict[str, Any]:
        # Read the version from the launched browser, which works on every platform, as the Firefox version does.
        return self.args.build_context_options(browser.version)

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


DEFAULT_XVFB_DISPLAY = ":99"


class _FirefoxHandles(_BrowserHandles):
    def __init__(self, *, storage_state: Path | None = None, xvfb_display: str = DEFAULT_XVFB_DISPLAY) -> None:
        super().__init__()
        self._storage_state = storage_state
        self._xvfb_display = xvfb_display
        self._xvfb: asyncio.subprocess.Process | None = None

    async def __aenter__(self) -> Self:
        if sys.platform != "darwin":
            self._xvfb = await asyncio.create_subprocess_exec(
                "/usr/bin/Xvfb",
                self._xvfb_display,
                "-screen",
                "0",
                "1440x900x24",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
        return await super().__aenter__()

    async def __aexit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc_value: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        try:
            await super().__aexit__(_exc_type, _exc_value, _traceback)
        finally:
            await self._stop_xvfb()

    def _build_env(self) -> dict[str, str | float | bool] | None:
        """Return the environment variables of the browser process, which uses Xvfb's display on Linux.

        The DISPLAY is passed only to the browser process rather than set in `os.environ`, so that the whole Python
        process isn't affected:
        - BrowserType | Playwright Python
          https://playwright.dev/python/docs/api/class-browsertype#browser-type-launch-option-env
        """
        if sys.platform == "darwin":
            return None
        return {**os.environ, "DISPLAY": self._xvfb_display}

    async def _launch(self, playwright: Playwright) -> Browser:
        return await playwright.firefox.launch(
            env=self._build_env(),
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
        """Take the exit screenshot if enabled, and always close the handles.

        A failed screenshot never replaces the exception raised in the body: it is logged as a warning instead,
        since the page that made the body fail (e.g. one that never fires "load") usually makes the screenshot fail
        too. After a successful body, the screenshot failure is raised, since the screenshot was requested explicitly
        and there's no other error to report.
        """
        try:
            if self._take_screenshot:
                await self._take_exit_screenshot(body_failed=_exc_value is not None)
        finally:
            await self._handles.__aexit__(_exc_type, _exc_value, _traceback)

    async def _take_exit_screenshot(self, *, body_failed: bool) -> None:
        if not body_failed:
            await self._handles.screenshot(path=self._screenshot_path)
            return
        with _log_failure("Failed to take the screenshot on exit: %s", self._screenshot_path):
            await self._handles.screenshot(path=self._screenshot_path)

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
        xvfb_display: str = DEFAULT_XVFB_DISPLAY,
    ) -> None:
        """Initialize.

        Args:
            storage_state: The file of the storage state to load into the context.
            take_screenshot: Whether to save a screenshot of the page on exit.
            screenshot_path: The path to save the screenshot on exit.
            xvfb_display: The display number of Xvfb started on Linux, such as `:99`. Specify a different one for
                each browser to launch 2 or more browsers at the same time.
        """
        super().__init__(
            _FirefoxHandles(storage_state=storage_state, xvfb_display=xvfb_display),
            take_screenshot=take_screenshot,
            screenshot_path=screenshot_path,
        )


class ResponseChecker:
    """Logs network responses whose URL contains a configured key fragment.

    The body isn't logged by default, since responses may contain personal data such as household accounts.
    """

    def __init__(self, key: str, *, log_level: int = logging.DEBUG, log_body: bool = False) -> None:
        """Initialize.

        Args:
            key: The fragment of the URL of the responses to log.
            log_level: The level to log the responses at.
            log_body: Whether to log the JSON body of the responses as well as the status and the URL.
        """
        self.logger = getLogger(__name__)
        self.key = key
        self.log_level = log_level
        self.log_body = log_body

    async def log_response(self, response: Response) -> None:
        """Log the status and the URL, and the JSON body if enabled, of matching non-static JSON responses."""
        url = response.url
        if self.key in url and not url.endswith((".js", ".css", ".png", ".svg", ".woff2")):
            with contextlib.suppress(Exception):
                body = await response.json()
                self.logger.log(self.log_level, "[network] %s %s", response.status, url)
                if self.log_body:
                    self.logger.log(self.log_level, "[network] body: %s", body)


class ScrapingBrowser(_BaseScrapingBrowser[_PlaywrightHandles]):
    """Async context manager for a Chromium browser, headless by default."""

    # Reason: The public constructor takes many options as keyword-only arguments like Playwright's own
    # `BrowserType.launch()`, and grouping them into an object would break the existing callers. Positional
    # arguments, which callers could mix up, are still limited by PLR0917:
    # - Ruff rule PLR0913 too-many-arguments
    #   https://docs.astral.sh/ruff/rules/too-many-arguments/
    # - Ruff rule PLR0917 too-many-positional-arguments
    #   https://docs.astral.sh/ruff/rules/too-many-positional-arguments/
    # - New rule: too many positional arguments · Issue #8946 · astral-sh/ruff
    #   https://github.com/astral-sh/ruff/issues/8946
    def __init__(  # noqa: PLR0913 # pylint: disable=too-many-arguments
        self,
        *,
        is_economizing: bool = False,
        storage_state: Path | None = None,
        response_checker: ResponseChecker | None = None,
        take_screenshot: bool = False,
        screenshot_path: str = "final_state.png",
        remote_debugging_port: int | None = DEFAULT_REMOTE_DEBUGGING_PORT,
        console_log_level: int | None = None,
        headless: bool = True,
    ) -> None:
        """Initialize.

        Args:
            is_economizing: Whether to add the arguments to save memory.
            storage_state: The file of the storage state to load into the context.
            response_checker: The checker to log the responses, or None not to log them.
            take_screenshot: Whether to save a screenshot of the page on exit.
            screenshot_path: The path to save the screenshot on exit.
            remote_debugging_port: The port of the remote debugging. The default 0 lets Chromium choose a free port,
                and None disables the remote debugging.
            console_log_level: The level to log the messages of the browser console at, or None not to log them.
                The messages aren't logged by default, since they may contain values of the page.
            headless: Whether to run the browser in headless mode. Set False to show the browser window, for example
                to watch the scraping while testing. A display is required, such as a desktop or Xvfb on Linux.
        """
        super().__init__(
            _PlaywrightHandles(
                is_economizing=is_economizing,
                storage_state=storage_state,
                remote_debugging_port=remote_debugging_port,
                headless=headless,
            ),
            take_screenshot=take_screenshot,
            screenshot_path=screenshot_path,
        )
        self._response_checker = response_checker
        self._console_log_level = console_log_level

    async def __aenter__(self) -> Self:
        await super().__aenter__()
        await self.enable_log_virtual_authenticator()
        return self

    async def enable_log_virtual_authenticator(self) -> None:
        """Enable logging of WebAuthn virtual authenticator usage and hide webdriver property for anti-bot evasion."""
        await self._handles.add_init_script(_WEBDRIVER_HIDE_SCRIPT)
        if self._console_log_level is not None:
            self._handles.on_console(self._log_console)
        if self._response_checker:
            self._handles.on_response(self._response_checker.log_response)

    def _log_console(self, message: ConsoleMessage) -> None:
        if self._console_log_level is not None:
            self.logger.log(self._console_log_level, "[browser:%s] %s", message.type, message.text)
