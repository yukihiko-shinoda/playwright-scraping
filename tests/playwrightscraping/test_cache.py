# SPDX-FileCopyrightText: Copyright (c) 2026 Yukihiko Shinoda
# SPDX-License-Identifier: MIT
"""Tests for cache module."""

from __future__ import annotations

from pathlib import Path

from playwrightscraping.cache import PlaywrightScrapingCache


class TestPlaywrightScrapingCache:
    """Tests for PlaywrightScrapingCache."""

    def test_directory_download_defaults_to_current_directory(self) -> None:
        assert PlaywrightScrapingCache().directory_download == Path("downloads")

    def test_ensure_exists(self, tmp_path: Path) -> None:
        cache = PlaywrightScrapingCache(tmp_path / "base")
        cache.ensure_exists()
        assert (tmp_path / "base" / "downloads").is_dir()
