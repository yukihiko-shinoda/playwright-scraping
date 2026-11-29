# SPDX-FileCopyrightText: Copyright (c) 2026 Yukihiko Shinoda
# SPDX-License-Identifier: MIT
"""Tests for api_common module."""

from __future__ import annotations

from pathlib import Path

from playwrightscraping.api_common import DEFAULT_BROWSER_ARGS
from playwrightscraping.api_common import DEFAULT_CUSTOM_USER_AGENT
from playwrightscraping.api_common import ECONOMIZING_BROWSER_ARGS
from playwrightscraping.api_common import LaunchArguments


class TestLaunchArguments:
    def test_browser_args_default(self) -> None:
        assert LaunchArguments().browser_args == DEFAULT_BROWSER_ARGS

    def test_browser_args_economizing(self) -> None:
        assert LaunchArguments(is_economizing=True).browser_args == DEFAULT_BROWSER_ARGS + ECONOMIZING_BROWSER_ARGS

    def test_context_options_default(self) -> None:
        options = LaunchArguments().context_options
        assert options["user_agent"] == DEFAULT_CUSTOM_USER_AGENT
        assert "Windows NT 10.0" in options["user_agent"]
        assert options["extra_http_headers"]["sec-ch-ua-platform"] == '"Windows"'
        assert options["accept_downloads"] is True
        assert "storage_state" not in options
        assert "record_video_dir" not in options

    def test_context_options_storage_state_and_video(self) -> None:
        options = LaunchArguments(storage_state=Path("state.json"), record_video_dir="videos").context_options
        assert options["storage_state"] == Path("state.json")
        assert options["record_video_dir"] == "videos"
