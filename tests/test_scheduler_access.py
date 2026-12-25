"""Scheduled workspace and permission choices must survive both execution paths."""

from types import SimpleNamespace

import pytest

from agent.task import runner, store
from agent.tools.scheduler import integration
from agent.workspace import project_store, session_prefs
from channel.channel_instances import resolve_project_dir
from channel.web.api.scheduler import _set_task_access


def test_task_access_validation_and_reset(tmp_path):
    action = {"type": "agent_task"}
    _set_task_access(action, {"project_dir": str(tmp_path), "task_permission": "workspace-write"})
    assert action["project_dir"] == str(tmp_path.resolve())
    with pytest.raises(ValueError):
        _set_task_access(action, {"project_dir": str(tmp_path / "missing")})
    with pytest.raises(ValueError):
        _set_task_access(action, {"task_permission": "invalid"})
    _set_task_access(action, {"project_dir": ""})
    assert "project_dir" not in action
    action["type"] = "send_message"
    _set_task_access(action, {})
    assert action == {"type": "send_message"}


def test_task_permission_cannot_raise_chat_limits(monkeypatch):
    action = {"origin_session_id": "chat", "permission_mode": "workspace-write", "task_permission": "full-access"}
    monkeypatch.setattr(session_prefs, "get_prefs", lambda *_: {"permission": "full-access"})
    assert integration._task_permission_mode({"action": action}) == "workspace-write"
    monkeypatch.setattr(session_prefs, "get_prefs", lambda *_: {"permission": "read-only"})
    assert integration._task_permission_mode({"action": action}) == "read-only"


def test_scheduled_access_is_scoped_to_each_run(tmp_path, monkeypatch):
    directory = tmp_path / "project"
    directory.mkdir()
    path = str(directory.resolve())
    monkeypatch.setattr(project_store, "_store_file", lambda: str(tmp_path / "projects.json"))
    board = store.TaskStore(str(tmp_path / "board.db"))
    monkeypatch.setattr(store, "get_task_store", lambda: board)
    monkeypatch.setattr(runner, "wake_runner", lambda: None)
    monkeypatch.setattr("agent.task.origin.serving_web_channel", lambda: None)
    runs = []

    def reply(prompt, context, **kwargs):
        sid = context.get("session_id")
        runs.append((resolve_project_dir(sid, "a"), context.get("delegated_permission_mode")))
        assert resolve_project_dir("other", "a") is None

    bridge = SimpleNamespace(agent_reply=reply)
    monkeypatch.setattr(runner, "_get_bridge", lambda: bridge)
    action = {"type": "agent_task", "channel_type": "web", "task_description": "test"}
    _set_task_access(action, {"project_dir": path, "task_permission": "read-only"})
    task = {"id": "example", "action": action}
    assert integration._execute_agent_task(task, bridge, "a")
    assert runner.handoff_scheduled_task(task, "a")
    queued = board.list_tasks(schedule_id="example")[0]
    runner._run_agent(queued, "a", "test", "token")
    assert runs == [(path, "read-only")] * 2
    assert resolve_project_dir(queued["session_id"], "a") is None
    assert not (tmp_path / "projects.json").exists()

    # A directory removed between scheduling and execution must stop the run.
    directory.rmdir()
    with pytest.raises(ValueError):
        runner._run_agent(queued, "a", "test", "token")
    assert len(runs) == 2
