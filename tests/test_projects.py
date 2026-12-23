"""Exercise the real JSON project store and SQLite sidebar without a running service."""

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from agent.memory.conversation_store import ConversationStore
from agent.workspace import project_store as projects, session_prefs
from channel.web.api.sessions import _annotate_sessions_with_projects, _list_sessions_across_agents


@pytest.fixture
def store_file(tmp_path, monkeypatch):
    path = tmp_path / "projects.json"
    monkeypatch.setattr(projects, "_store_file", lambda: str(path))
    monkeypatch.setattr("common.state_dir.state_root_str", lambda: str(tmp_path))
    return path


def test_registered_projects_outlive_recent_limit(tmp_path, store_file, monkeypatch):
    monkeypatch.setattr(projects, "MAX_RECENTS", 1)
    for name in ("one", "two"):
        directory = tmp_path / name
        directory.mkdir()
        projects.register_project(str(directory))
    assert [item["name"] for item in projects.list_recents()] == ["two"]
    assert [item["name"] for item in projects.list_projects()] == ["two", "one"]
    first = str(tmp_path / "one")
    projects.rename_project(first, "renamed")
    projects.rename_project(first, "")
    assert len(projects.list_projects()) == 2
    projects.delete_project(first)
    assert [item["name"] for item in projects.list_projects()] == ["two"]
    assert (tmp_path / "one").is_dir()


def test_legacy_session_path_honors_project_rename(tmp_path, store_file):
    root = str(tmp_path.resolve())
    legacy = root + "/."
    data = {"sessions": {"a::1": legacy}, "meta": {root: {"display_name": "Custom"}}}
    store_file.write_text(json.dumps(data), encoding="utf-8")
    snapshot = projects.ProjectSnapshot()
    assert snapshot.display_name(snapshot.project_map("a")["1"]) == "Custom"


def test_legacy_records_and_malformed_entries(tmp_path, store_file):
    root = str(tmp_path.resolve())
    data = {
        "sessions": {"a::1": root, "b::1": {"path": root}, "a::bad": {"path": []}, "a::broken": [1]},
        "recents": [root, {"path": 1}, None],
        "meta": {root: {"display_name": 42}},
    }
    store_file.write_text(json.dumps(data), encoding="utf-8")
    assert projects.get_project_map("a") == {"1": root}
    assert projects.get_project_dir("broken", "a") is None
    assert projects.list_recents() == [{"path": root, "name": tmp_path.name}]
    assert projects.delete_project(root, "a") == 1
    assert projects.get_project_dir("1", "b") == root
    assert projects.get_project_dir("1", "a") is None


def test_session_list_reads_projects_once(tmp_path, store_file):
    store = ConversationStore(tmp_path / "history.db", agent_id="a")
    path = str(tmp_path.resolve())
    for sid in ("one", "two", "three"):
        store.create_session(sid, channel_type="web")
        projects.set_project_dir(sid, path, "a")
    store.set_pinned("two", True, user_id="alice")
    assert not any(s["pinned"] for s in store.list_sessions(user_id="bob")["sessions"])
    result = store.list_sessions(channel_type="web", page_size=2, user_id="alice")
    projects.rename_project(path, "Workspace")
    projects.set_order([projects.DEFAULT_SPACE_KEY, path, path])
    with patch.object(projects, "_load", wraps=projects._load) as load:
        _annotate_sessions_with_projects(store, result, "a")
    assert result["sessions"][0]["session_id"] == "two"
    assert all(s["project"] == {"path": path, "name": "Workspace"} for s in result["sessions"])
    assert result["spaces"][0]["count"] == 3
    assert result["project_order"] == [projects.DEFAULT_SPACE_KEY, path]
    assert result["projects"] == [{"path": path, "name": "Workspace"}]
    assert load.call_count == 1


def test_merged_sessions_use_winning_agent_project(tmp_path, store_file, monkeypatch):
    profiles = [SimpleNamespace(id=name, name=name, workspace=name, avatar="") for name in ("a", "b")]
    registry = SimpleNamespace(list=lambda include_disabled: profiles)
    stores = {p.id: ConversationStore(tmp_path / "history.db", agent_id=p.id) for p in profiles}
    monkeypatch.setattr("agent.registry.get_agent_registry", lambda: registry)
    monkeypatch.setattr("agent.memory.get_conversation_store", stores.get)
    monkeypatch.setattr(session_prefs, "members_index", lambda: {})
    stores["a"].create_session("shared", channel_type="web")
    stores["b"].append_messages("shared", [{"role": "user", "content": "hello"}], channel_type="web")
    path = projects.set_project_dir("shared", str(tmp_path), "b")
    with patch.object(projects, "_load", wraps=projects._load) as load:
        result = _list_sessions_across_agents(1, 50)
    assert load.call_count == 1
    assert result["total"] == result["space_count"] == 1
    assert result["sessions"][0]["agent"]["id"] == "b"
    assert result["spaces"][0]["path"] == path


def test_invalid_rosters_do_not_hide_valid_sessions(tmp_path, monkeypatch):
    file = tmp_path / "prefs.json"
    monkeypatch.setattr(session_prefs, "_store_file", lambda: str(file))
    sessions = {
        "a::one": {"members": 1, "model": "custom"},
        "a::two": {"members": "invalid"},
        "a::three": {"members": ["b", None, {}, "c"]},
    }
    file.write_text(json.dumps({"sessions": sessions}), encoding="utf-8")
    assert session_prefs.members_index() == {("a", "three"): ["b", "c"]}
    assert session_prefs.get_prefs("one", "a") == {"model": "custom"}
    session_prefs.forget_agent("b")
    assert session_prefs.get_prefs("three", "a") == {"members": ["c"]}
    assert json.loads(file.read_text(encoding="utf-8"))["sessions"]["a::two"] == sessions["a::two"]


def test_session_preferences_are_isolated_and_survive_invalid_writes(tmp_path, monkeypatch):
    file = tmp_path / "prefs.json"
    monkeypatch.setattr(session_prefs, "_store_file", lambda: str(file))
    session_prefs.set_prefs("same", "a", members=["b"], model="first")
    session_prefs.set_prefs("same", "b", model="second")
    session_prefs.forget_agent("b")
    assert session_prefs.get_prefs("same", "a") == {"model": "first"}
    assert session_prefs.get_prefs("same", "b") == {}
    file.write_bytes(b'{"sessions": []}')
    with pytest.raises(ValueError, match="invalid sessions"):
        session_prefs.set_prefs("other", "a", model="third")
    assert file.read_bytes() == b'{"sessions": []}'
