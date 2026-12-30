"""Permanent session deletion across Agent scopes in the shared SQLite file."""

import json
import sqlite3
from contextlib import closing
from unittest.mock import Mock

import pytest

from agent import memory, registry
from agent.memory.conversation_store import ConversationStore
from agent.task import runner
from agent.tools.agent_delegate.agent_delegate import AgentDelegateTool
from agent.workspace import project_store, session_prefs
from bridge.bridge import Bridge
from channel.web.web_channel import build_app


@pytest.fixture
def stores(tmp_path, monkeypatch):
    # Use the same empty storage key as the real default Agent.
    profiles = [registry.AgentProfile(a, a, str(tmp_path / a)) for a in ("host", "team_a", "team_b")]
    roster = registry.AgentRegistry(profiles, "host")
    monkeypatch.setattr(registry, "get_agent_registry", lambda: roster)
    db = tmp_path / "index.db"
    handles = {p.id: ConversationStore(db, "" if p.id == "host" else p.id) for p in profiles}
    yield handles
    for store in handles.values():
        store.close_thread_connection()


def add_turn(stores, agent, sid, run, parent=""):
    store = stores[agent]
    assert store.create_run(
        run,
        agent_id=agent,
        session_id=sid,
        parent_run_id=parent,
        task_source="delegation" if parent else "",
        status="done",
    )
    assert store.append_messages(
        sid,
        [{"role": "user", "content": run}],
        channel_type="agent" if parent else "web",
        run_id=run,
        creator_user_id="alice",
    )
    assert store.set_pinned(sid, True, "alice")
    assert store.record_artifacts(sid, [{"path": str(store._db_path.parent / run)}]) == 1


def check_rows(tmp_path, expected):
    # Runs use explicit Agent IDs even where transcripts use the default key.
    with closing(sqlite3.connect(tmp_path / "index.db")) as db:
        for table in ("sessions", "messages", "session_pins", "runs", "artifacts"):
            rows = db.execute(f"SELECT agent_id, session_id FROM {table}").fetchall()
            assert sorted((aid or "host", sid) for aid, sid in rows) == sorted(expected), table


def test_web_delete_nested_delegations(stores, tmp_path, monkeypatch):
    # Exercise the actual HTTP route without using any real project or chat data.
    monkeypatch.setattr(memory, "get_conversation_store", lambda workspace: stores["host"])
    monkeypatch.setattr(Bridge(), "get_agent_bridge", Mock())
    monkeypatch.setattr(session_prefs, "members_index", lambda: {})
    monkeypatch.setattr(session_prefs, "forget_session", Mock())
    monkeypatch.setattr(project_store, "forget_session", Mock())
    monkeypatch.setattr("channel.web.api.sessions.WebChannel", Mock())
    app = build_app()
    root = "session_abc"
    child = AgentDelegateTool._session_id("host", "team_a", root)
    nested = AgentDelegateTool._session_id("team_a", "team_b", root)
    other = AgentDelegateTool._session_id("team_b", "host", "session_other")
    add_turn(stores, "host", root, "main")
    add_turn(stores, "team_a", child, "child", "main")
    add_turn(stores, "team_b", nested, "nested", "child")
    add_turn(stores, "team_b", "session_other", "second")
    add_turn(stores, "host", other, "unrelated", "second")
    (tmp_path / "child").write_text("keep me")

    def delete(user):
        response = app.request(f"/api/sessions/{root}?agent_id=host", method="DELETE", headers={"X-Cow-User-Id": user})
        return json.loads(response.data)

    assert delete("bob")["code"] == "creator_only"
    assert stores["team_b"].load_messages(nested)
    assert delete("alice")["status"] == "success"
    check_rows(tmp_path, [("team_b", "session_other"), ("host", other)])
    assert (tmp_path / "child").read_text() == "keep me"


def test_default_target_and_same_session_id(stores, tmp_path):
    root = "session_shared"
    child = AgentDelegateTool._session_id("team_a", "host", root)
    other = AgentDelegateTool._session_id("team_b", "host", root)
    add_turn(stores, "team_a", root, "first")
    add_turn(stores, "host", child, "child", "first")
    add_turn(stores, "team_b", root, "second")
    add_turn(stores, "host", other, "other", "second")
    # The child transcript must still be found after its run has been deleted.
    assert stores["host"].delete_run("child")
    stores["team_a"].clear_session(root, delete_related=True)
    check_rows(tmp_path, [("team_b", root), ("host", other)])


def test_retry_keeps_history_until_task_deleted(stores, tmp_path, monkeypatch):
    bridge = Mock()
    bridge.get_conversation_store.return_value = stores["host"]
    monkeypatch.setattr(runner, "_get_bridge", lambda: bridge)
    task = {"id": 1, "agent_id": "host", "session_id": "task_1"}
    add_turn(stores, "host", "task_1", "attempt")
    runner._clear_task_session(task)
    assert not stores["host"].load_messages("task_1")
    assert stores["host"].get_run("attempt")
    tasks = Mock()
    tasks.get_task.return_value = dict(task, status="done")
    monkeypatch.setattr(runner.st, "get_task_store", lambda: tasks)
    assert runner.delete_task(1)
    check_rows(tmp_path, [])


def test_expired_delegation_and_unrelated_web_chat(stores, tmp_path):
    root = "session_expired"
    child = AgentDelegateTool._session_id("host", "team_a", root)
    similar = AgentDelegateTool._session_id("host", "team_b", root)
    add_turn(stores, "host", root, "main")
    add_turn(stores, "team_a", child, "child", "main")
    add_turn(stores, "team_b", similar, "web")
    # Expiry removed the transcript but left its run and artifact entry behind.
    stores["team_a"].clear_session(child)
    stores["host"].clear_session(root, delete_related=True)
    check_rows(tmp_path, [("team_b", similar)])


def test_failed_delete_rolls_back_history(stores, tmp_path):
    root = "session_rollback"
    child = AgentDelegateTool._session_id("host", "team_a", root)
    add_turn(stores, "host", root, "main")
    add_turn(stores, "team_a", child, "child", "main")
    # Abort the last step, after the other tables have already been modified.
    with closing(sqlite3.connect(tmp_path / "index.db")) as db:
        db.execute("CREATE TRIGGER fail BEFORE DELETE ON sessions BEGIN SELECT RAISE(ABORT, 'blocked'); END")
    with pytest.raises(sqlite3.IntegrityError, match="blocked"):
        stores["host"].clear_session(root, delete_related=True)
    check_rows(tmp_path, [("host", root), ("team_a", child)])
