"""Verify mutable request state never carries over to another user or message."""

import json
import os
import stat

import pytest

import config
from agent import user_settings, users
from bridge.context import Context, ContextType
from bridge.reply import Reply
from channel import chat_channel
from channel.web.core._common import _read_config_file_for_write, _write_config_file_for_write
from plugins.event import EventAction


def test_nested_user_scope_restores_config_and_path(tmp_path, monkeypatch):
    base = {"agent_workspace": str(tmp_path), "model": "shared", "web_port": 9899}
    monkeypatch.setattr(config, "config", base)
    file = user_settings.user_config_file(base, "alice")
    file.parent.mkdir(parents=True)
    file.write_text(json.dumps({"model": "personal", "web_port": 1234}), encoding="utf-8")
    with user_settings.user_settings_scope("alice"):
        assert config.conf()["model"] == "personal"
        assert config.conf()["web_port"] == 9899
        with user_settings.user_settings_scope(users.DEFAULT_USER_ID):
            assert config.conf() is base
            assert config.active_config_override_path() is None
        assert user_settings.active_user_id() == "alice"
        assert config.active_config_override_path() == str(file)
        assert config.conf()["model"] == "personal"
    assert config.conf() is base
    assert config.active_config_override_path() is None


def test_invalid_personal_config_is_not_a_new_config(tmp_path, monkeypatch):
    base = {"agent_workspace": str(tmp_path)}
    monkeypatch.setattr(config, "config", base)
    file = user_settings.user_config_file(base, "alice")
    with user_settings.user_settings_scope("alice"):
        assert _read_config_file_for_write() == {}
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b"[]")
        with pytest.raises(ValueError, match="expected a JSON object"):
            _read_config_file_for_write()
        assert file.read_bytes() == b"[]"


def test_personal_atomic_write_preserves_previous_file_on_failure(tmp_path, monkeypatch):
    base = {"agent_workspace": str(tmp_path)}
    monkeypatch.setattr(config, "config", base)
    file = user_settings.user_config_file(base, "alice")
    global_file = tmp_path / "config.json"
    with user_settings.user_settings_scope("alice"):
        _write_config_file_for_write(str(global_file), {"label": "中文"})
        if os.name == "posix":
            assert stat.S_IMODE(file.stat().st_mode) & 0o077 == 0
        with pytest.raises(TypeError):
            _write_config_file_for_write(str(global_file), {"bad": object()})
        assert json.loads(file.read_text(encoding="utf-8")) == {"label": "中文"}
        assert not global_file.exists()
        assert not list(file.parent.glob("*.tmp"))


def test_plugin_reply_is_new_per_message(monkeypatch):
    class Plugin:
        def emit_event(self, event):
            event.action = EventAction.BREAK_PASS
            return event

    monkeypatch.setattr(chat_channel, "PluginManager", Plugin)
    channel = object.__new__(chat_channel.ChatChannel)
    context = Context(ContextType.FILE, "example.txt")
    first = channel._generate_reply(context)
    first.content = "previous"
    assert channel._generate_reply(context).content is None
    provided = Reply()
    assert channel._generate_reply(context, provided) is provided
