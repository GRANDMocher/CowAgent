"""Exercise installer callbacks and update failures without changing the host."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent.tools.browser import browser_env
from cli import update_service
from cli.commands import install


def test_linux_browser_installer_stream(monkeypatch, tmp_path):
    monkeypatch.setattr("cli.utils.get_cli_language", lambda: "en")
    monkeypatch.setattr(install, "sys", SimpleNamespace(platform="linux", executable="python"))
    monkeypatch.setattr(install, "_is_frozen", lambda: False)
    monkeypatch.setattr(install, "_get_glibc_version", lambda: (2, 27))
    monkeypatch.setattr(install, "_pip_install", Mock(return_value=0))
    monkeypatch.setattr(install, "_get_installed_version", lambda: install.PLAYWRIGHT_LEGACY_VERSION)
    monkeypatch.setattr(browser_env, "capability_summary", lambda: {})
    monkeypatch.setattr(browser_env, "browsers_download_dir", lambda: str(tmp_path))
    monkeypatch.setattr(install, "_is_china_network", lambda: False)
    monkeypatch.setattr(install, "_apt_install", Mock(return_value=1))
    monkeypatch.setattr(install, "_playwright_cli", Mock(return_value=1))
    output = []

    def stream(message, color):
        output.append((message, color))

    assert install.run_install_browser(stream=stream) == 1
    assert any("Installing CJK font" in message and color is None for message, color in output)
    assert output[-1] == ("Failed to install Chromium.", "red")


def test_pull_failure_does_not_install_or_reset(monkeypatch, tmp_path):
    calls = Mock()
    monkeypatch.setattr(update_service, "ensure_clean_checkout", calls.check)
    monkeypatch.setattr(update_service, "run_git_pull", calls.pull)
    monkeypatch.setattr(update_service, "install_requirements", calls.install)
    monkeypatch.setattr(update_service, "git_reset_hard", calls.reset)
    calls.pull.return_value = SimpleNamespace(returncode=1, stdout="offline")
    with pytest.raises(update_service.UpdateError, match="git pull failed"):
        update_service.apply_source_update(str(tmp_path), restore_sha="before")
    calls.pull.assert_called_once_with(str(tmp_path), ff_only=True)
    calls.install.assert_not_called()
    calls.reset.assert_not_called()
