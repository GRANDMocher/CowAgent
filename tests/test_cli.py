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


def test_update_auth_is_opt_in_and_prefers_environment(monkeypatch, tmp_path):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(update_service, "get_project_root", lambda: str(tmp_path))
    account = SimpleNamespace(returncode=1, stdout="")
    monkeypatch.setattr(update_service, "_run", Mock(return_value=account))
    gcm = Mock(return_value=SimpleNamespace(returncode=0, stdout="username=test\npassword=example\n"))
    monkeypatch.setattr(update_service.subprocess, "run", gcm)
    assert "Authorization" not in update_service._github_headers()
    gcm.assert_not_called()

    account.returncode, account.stdout = 0, "test\n"
    assert update_service._github_headers()["Authorization"] == "Bearer example"
    assert gcm.call_args.kwargs["env"]["GCM_INTERACTIVE"] == "never"
    assert "host=github.com\nusername=test\n" in gcm.call_args.kwargs["input"]
    monkeypatch.setenv("GITHUB_TOKEN", "override")
    assert update_service._github_headers()["Authorization"] == "Bearer override"
    gcm.assert_called_once()
    monkeypatch.delenv("GITHUB_TOKEN")
    gcm.return_value.returncode = 1
    with pytest.raises(update_service.UpdateCheckError, match="auth"):
        update_service._github_headers()


@pytest.mark.parametrize(
    "status, headers, code, retry_at",
    [
        (403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1200"}, "rate_limit", 1200),
        (403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "invalid"}, "rate_limit", None),
        (429, {"Retry-After": "30"}, "rate_limit", 1030),
        (429, {}, "rate_limit", None),
        (403, {"X-RateLimit-Remaining": "50"}, "forbidden", None),
        (401, {}, "auth", None),
    ],
)
def test_update_check_error(monkeypatch, status, headers, code, retry_at):
    monkeypatch.setattr(update_service, "_github_headers", lambda: {})
    monkeypatch.setattr(update_service, "time", SimpleNamespace(time=lambda: 1000))
    response = SimpleNamespace(status_code=status, headers=headers, text="private response")
    monkeypatch.setattr("requests.get", Mock(return_value=response))
    with pytest.raises(update_service.UpdateCheckError) as error:
        update_service.fetch_github_releases()
    assert (error.value.code, error.value.retry_at) == (code, retry_at)
