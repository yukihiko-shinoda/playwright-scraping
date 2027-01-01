# SPDX-FileCopyrightText: Copyright (c) 2026 Yukihiko Shinoda
# SPDX-License-Identifier: MIT
"""Tests for api_common module."""

from __future__ import annotations

import json

# Reason: The test runs a child Python process to verify that importing the package doesn't start a subprocess:
# - Blacklist Imports (B404: import_subprocess) | Bandit
#   https://bandit.readthedocs.io/en/latest/blacklists/blacklist_imports.html
import subprocess  # nosec B404
import sys
from pathlib import Path

import pytest

from playwrightscraping import api_common
from playwrightscraping.api_common import DEFAULT_BROWSER_ARGS
from playwrightscraping.api_common import ECONOMIZING_BROWSER_ARGS
from playwrightscraping.api_common import LaunchArguments

# The child process makes every subprocess launch fail, then imports the package.
CODE_IMPORT_WITHOUT_SUBPROCESS = """
import subprocess

def fail(*args, **kwargs):
    raise AssertionError("subprocess started on import")

subprocess.Popen.__init__ = fail
import playwrightscraping
"""


class TestModuleImport:
    """Tests for importing the package."""

    def test_does_not_start_subprocess(self) -> None:
        """Importing the package doesn't start any subprocess such as `chrome --version`."""
        # Reason: The command is the running Python interpreter with constant code, without shell:
        # - B603: subprocess_without_shell_equals_true | Bandit
        #   https://bandit.readthedocs.io/en/latest/plugins/b603_subprocess_without_shell_equals_true.html
        # - Ruff rule S603 subprocess-without-shell-equals-true
        #   https://docs.astral.sh/ruff/rules/subprocess-without-shell-equals-true/
        result = subprocess.run(  # noqa: S603 # nosec B603
            [sys.executable, "-c", CODE_IMPORT_WITHOUT_SUBPROCESS],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr


class TestDefaultCustomUserAgent:
    """Tests for the deprecated constant DEFAULT_CUSTOM_USER_AGENT."""

    def test_deprecated(self) -> None:
        with pytest.deprecated_call():
            user_agent = api_common.DEFAULT_CUSTOM_USER_AGENT
        assert "Windows NT 10.0" in user_agent

    def test_unknown_attribute(self) -> None:
        with pytest.raises(AttributeError):
            _ = api_common.UNKNOWN_ATTRIBUTE


class TestLaunchArguments:
    """Tests for LaunchArguments."""

    def test_browser_args_default(self) -> None:
        assert LaunchArguments().browser_args == [*DEFAULT_BROWSER_ARGS, "--remote-debugging-port=0"]

    def test_browser_args_economizing(self) -> None:
        assert LaunchArguments(is_economizing=True).browser_args == [
            *DEFAULT_BROWSER_ARGS,
            "--remote-debugging-port=0",
            *ECONOMIZING_BROWSER_ARGS,
        ]

    def test_browser_args_fixed_remote_debugging_port(self) -> None:
        assert "--remote-debugging-port=9222" in LaunchArguments(remote_debugging_port=9222).browser_args

    def test_browser_args_without_remote_debugging(self) -> None:
        browser_args = LaunchArguments(remote_debugging_port=None).browser_args
        assert not any(arg.startswith("--remote-debugging-port") for arg in browser_args)

    def test_build_context_options_user_agent(self) -> None:
        user_agent = LaunchArguments().build_context_options("159.0.8154.6")["user_agent"]
        assert "Chrome/159.0.0.0" in user_agent
        assert "Windows NT 10.0" in user_agent

    def test_build_context_options_extra_http_headers(self) -> None:
        headers = LaunchArguments().build_context_options("159.0.8154.6")["extra_http_headers"]
        assert headers["sec-ch-ua"].startswith('"Chromium";v="159"')
        assert headers["sec-ch-ua-platform"] == '"Windows"'

    @pytest.mark.parametrize("key", ["viewport", "record_video_size"])
    def test_build_context_options_size_is_json_serializable(self, key: str) -> None:
        """Playwright sends the sizes as JSON, so they must not be a read-only mapping."""
        size = LaunchArguments().build_context_options("159.0.8154.6")[key]
        assert json.loads(json.dumps(size)) == {"width": 1280, "height": 900}

    def test_build_context_options_without_storage_state_and_video(self) -> None:
        options = LaunchArguments().build_context_options("159.0.8154.6")
        assert options["accept_downloads"] is True
        assert "storage_state" not in options
        assert "record_video_dir" not in options

    def test_build_context_options_storage_state_and_video(self) -> None:
        launch_arguments = LaunchArguments(storage_state=Path("state.json"), record_video_dir="videos")
        options = launch_arguments.build_context_options("159.0.8154.6")
        assert options["storage_state"] == Path("state.json")
        assert options["record_video_dir"] == "videos"

    def test_context_options_deprecated(self) -> None:
        with pytest.deprecated_call():
            options = LaunchArguments().context_options
        assert "Windows NT 10.0" in options["user_agent"]
