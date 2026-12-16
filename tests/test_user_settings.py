"""个人管理（配置 / 记忆 / 集成）随模拟用户隔离。"""

import json

import pytest

import config
from agent import user_settings
from agent.users import DEFAULT_USER_ID
from config import Config


@pytest.fixture
def isolated_base_config(tmp_path, monkeypatch):
    """把全局配置替换成测试用实例配置，并恢复现场。"""
    original = config.config
    cfg = Config({
        "agent_workspace": str(tmp_path),
        "model": "base-model",
        "agent_max_steps": 500,
        "web_password": "server-password",
    })
    monkeypatch.setattr(config, "config", cfg)
    yield tmp_path
    monkeypatch.setattr(config, "config", original)


def test_non_default_user_gets_clean_defaults_and_own_overlay(isolated_base_config):
    from channel.web.core._common import (
        _read_config_file_for_write,
        _write_config_file_for_write,
    )

    root = isolated_base_config
    with user_settings.user_settings_scope("HumanUserXiaoWang"):
        effective = config.conf()
        assert effective.get("agent_max_steps") == 100  # 模板默认值，不继承默认用户
        assert effective.get("web_password") == "server-password"  # 实例级鉴权保留
        overlay = _read_config_file_for_write()
        assert overlay == {}
        overlay["agent_max_steps"] = 42
        _write_config_file_for_write(str(root / "config.json"), overlay)

    # 默认用户的全局 config.json 不能被个人保存改写。
    assert not (root / "config.json").exists()
    overlay_path = root / "users" / "HumanUserXiaoWang" / "config.json"
    assert json.loads(overlay_path.read_text(encoding="utf-8"))["agent_max_steps"] == 42

    with user_settings.user_settings_scope("HumanUserXiaoWang"):
        assert config.conf().get("agent_max_steps") == 42
        assert config.active_config_override_path() == str(overlay_path)
        assert user_settings.active_user_id() == "HumanUserXiaoWang"
        assert user_settings.active_user_is_explicit()

    with user_settings.user_settings_scope(DEFAULT_USER_ID):
        assert config.conf().get("agent_max_steps") == 500
        assert config.active_config_override_path() is None


def test_agent_ownership_check_normalises_request_user(monkeypatch):
    monkeypatch.setattr(user_settings, "owner_of_agent", lambda agent_id: "HumanUserXiaoWang")
    assert user_settings.agent_owned_by_user("w-agent", "HumanUserXiaoWang") is True
    assert user_settings.agent_owned_by_user("w-agent", DEFAULT_USER_ID) is False
    # 未携带模拟用户的旧调用保持放行
    assert user_settings.agent_owned_by_user("w-agent", "") is True


def test_guest_profile_owner_sidecar(tmp_path, monkeypatch):
    from agent.guest import profile

    monkeypatch.setattr(profile, "guests_root", lambda: str(tmp_path))
    slug = "demo"
    (tmp_path / slug).mkdir()
    assert profile.profile_owner(slug) == DEFAULT_USER_ID
    profile.set_profile_owner(slug, "HumanUserXiaoWang")
    assert profile.profile_owner(slug) == "HumanUserXiaoWang"
    assert profile.profile_owned_by(slug, "HumanUserXiaoWang") is True
    assert profile.profile_owned_by(slug, DEFAULT_USER_ID) is False
