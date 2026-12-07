# SPDX-FileCopyrightText: Copyright (c) 2026 Yukihiko Shinoda
# SPDX-License-Identifier: MIT
"""Shared fixtures for tests."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from playwright.sync_api import sync_playwright

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from playwright.sync_api import Page

HTML_WITH_HIDDEN_TEXT = """
<html><body>
  <p id="visible">Visible text</p>
  <p id="hidden" style="display: none">Hidden text</p>
  <p id="empty"></p>
</body></html>
"""


@pytest.fixture
def sync_page() -> Iterator[Page]:
    """Yield a page of the synchronous Playwright API loaded with `HTML_WITH_HIDDEN_TEXT`."""
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.set_content(HTML_WITH_HIDDEN_TEXT)
        yield page
        browser.close()


@pytest.fixture
def unwritable_screenshot_path(tmp_path: Path) -> Path:
    """Return a PNG path that is an existing directory, so that saving a screenshot to it fails for real."""
    path = tmp_path / "final.png"
    path.mkdir()
    return path


@pytest.fixture
def unwritable_har_path(tmp_path: Path) -> Path:
    """Return a HAR path that is an existing directory, so that closing a context recording to it fails for real."""
    path = tmp_path / "network.har"
    path.mkdir()
    return path


@pytest.fixture
def missing_storage_state_path(tmp_path: Path) -> Path:
    """Return a storage state path that doesn't exist, so that creating a context fails after launching a browser."""
    return tmp_path / "missing.json"
