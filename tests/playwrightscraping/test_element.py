# SPDX-FileCopyrightText: Copyright (c) 2026 Yukihiko Shinoda
# SPDX-License-Identifier: MIT
"""Tests for element module."""

from __future__ import annotations

from typing import TYPE_CHECKING

from playwrightscraping.element import get_text

if TYPE_CHECKING:
    from playwright.sync_api import Page


class TestGetText:
    """Tests for get_text()."""

    def test_visible_text(self, sync_page: Page) -> None:
        assert get_text(sync_page.locator("#visible")) == "Visible text"

    def test_falls_back_to_text_content_for_hidden_element(self, sync_page: Page) -> None:
        assert get_text(sync_page.locator("#hidden")) == "Hidden text"

    def test_empty_element(self, sync_page: Page) -> None:
        assert get_text(sync_page.locator("#empty")) == ""
