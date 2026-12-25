"""Publishing identity follows the task, independently of its executor."""

import json
import time

import pytest

from agent import memory, registry
from agent.memory.conversation_store import ConversationStore
from agent.task import runner, store
from agent.task.origin import origin_from_context
from agent.tools.scheduler import integration
from agent.tools.scheduler.scheduler_tool import SchedulerTool
from agent.tools.scheduler.task_store import TaskStore
from bridge.context import Context, ContextType
from channel.web.api import scheduler
from channel.web.web_channel import build_app


@pytest.fixture
def task_api(tmp_path, monkeypatch):
    profiles = [
        registry.AgentProfile("other", "Other", "other", user_id="bob"),
        registry.AgentProfile("mine", "Mine", "mine", user_id="alice", default_for_user=True),
        registry.AgentProfile("twin", "Twin", "twin", user_id="alice", kind="avatar"),
        registry.AgentProfile("off", "Off", "off", user_id="alice", enabled=False),
    ]
    roster = registry.AgentRegistry(profiles, "other")
    board = store.TaskStore(str(tmp_path / "tasks.db"))
    schedules = TaskStore(str(tmp_path / "schedules.json"))
    monkeypatch.setattr(registry, "get_agent_registry", lambda: roster)
    monkeypatch.setattr(store, "get_task_store", lambda: board)
    monkeypatch.setattr(runner, "wake_runner", lambda: None)
    monkeypatch.setattr(scheduler, "_global_task_store", lambda: schedules)
    monkeypatch.setattr(integration, "get_task_store", lambda: schedules)
    runs = ConversationStore(tmp_path / "runs.db")
    monkeypatch.setattr(memory, "get_conversation_store", lambda: runs)
    app = build_app()

    def request(path, data=None, user="alice"):
        response = app.request(
            path if path.startswith("/") else "/api/" + path,
            method="POST" if data else "GET",
            headers={"X-Cow-User-Id": user, "Content-Type": "application/json"},
            data=json.dumps(data) if data else "",
        )
        result = json.loads(response.data)
        if result.get("code") == "creator_only":
            assert response.status.startswith("403")
        return result

    return request


def test_board_owned_executors_and_publisher(task_api):
    for agent in ("other", "off", "missing"):
        assert task_api("tasks", {"prompt": "test", "agent_id": agent})["status"] == "error"
    assert task_api("tasks", {"prompt": "test"}, user="empty")["status"] == "error"
    assert task_api("tasks", {"prompt": "test"})["task"]["agent_id"] == "mine"
    task = task_api("tasks", {"prompt": "test", "agent_id": "twin", "creator_user_id": "bob"})["task"]
    assert task["agent_id"] == "twin"
    assert task_api("tasks/" + str(task["id"]), user="bob")["task"]["creator_user_id"] == "alice"
    assert all(t["creator_user_id"] == "alice" for t in task_api("tasks", user="bob")["tasks"])


def test_schedule_keeps_publisher_after_edit_and_handoff(task_api):
    payload = {
        "name": "example",
        "action": {"type": "agent_task", "channel_type": "web", "task_description": "example"},
        "schedule": {"type": "interval", "seconds": 3600},
        "agent_id": "other",
    }
    assert task_api("scheduler/create", payload)["status"] == "error"
    task = task_api("scheduler/create", dict(payload, agent_id="twin"))["task"]
    payload.update(task_id=task["id"], creator_user_id="bob")
    assert task_api("scheduler/update", payload)["status"] == "error"
    assert task_api("scheduler/update", payload, user="bob")["code"] == "creator_only"
    updated = task_api("scheduler/update", dict(payload, agent_id="mine"))["task"]
    assert updated["agent_id"] == "mine" and updated["creator_user_id"] == "alice"
    assert runner.handoff_scheduled_task(updated, "mine", trigger="manual")
    assert task_api("tasks")["tasks"][0]["creator_user_id"] == "alice"
    now = int(time.time())
    calendar = task_api(f"scheduler/calendar?bounds={now - 60},{now + 7200}")
    assert calendar["items"] and all(i["creator_user_id"] == "alice" for i in calendar["items"])
    dense = task_api(f"scheduler/calendar?bounds={now - 60},{now + 86300}")
    assert dense["summaries"][0]["creator_user_id"] == "alice"


def test_chat_created_tasks_keep_sender(task_api):
    context = Context(ContextType.TEXT, "test")
    context["creator_user_id"] = "alice"
    context["agent_id"] = "other"
    context["session_id"] = context["receiver"] = "chat"
    assert origin_from_context(context)["creator_user_id"] == "alice"
    tool = SchedulerTool({"channel_type": "web"})
    tool.current_context = context
    tool.task_store = integration.get_task_store()
    tool._create_task(name="test", message="hello", schedule_type="interval", schedule_value="3600")
    assert task_api("scheduler")["tasks"][0]["creator_user_id"] == "alice"
    task_id = tool.task_store.list_tasks()[0]["id"]
    context["creator_user_id"] = "bob"
    tool._disable_task(task_id=task_id)
    assert tool.task_store.get_task(task_id)["enabled"]
    context["creator_user_id"] = "alice"
    tool._disable_task(task_id=task_id)
    assert not tool.task_store.get_task(task_id)["enabled"]


def test_run_history_keeps_publisher_without_schedule(task_api):
    task = {"id": "expired", "name": "test", "creator_user_id": "alice", "action": {"type": "send_message"}}
    runs, run_id = integration._record_scheduler_run(task, "other")
    runs.finish_run(run_id, status="done")
    assert task_api(f"scheduler/runs/detail?run_id={run_id}", user="bob")["run"]["creator_user_id"] == "alice"
    now = int(time.time())
    calendar = task_api(f"scheduler/calendar?bounds={now - 60},{now + 60}")
    assert calendar["items"][0]["creator_user_id"] == "alice"
    assert task_api("scheduler/runs/delete", {"run_id": run_id}, user="bob")["code"] == "creator_only"
    assert task_api("scheduler/runs/delete", {"run_id": run_id})["status"] == "success"


def test_only_publisher_can_operate_schedule(task_api):
    payload = {
        "name": "shared",
        "action": {"type": "send_message", "channel_type": "web", "content": "test"},
        "schedule": {"type": "interval", "seconds": 3600},
    }
    task = task_api("scheduler/create", payload)["task"]
    body = {"task_id": task["id"], "enabled": False, "creator_user_id": "bob", "name": "changed"}
    for operation in ("update", "toggle", "run", "delete"):
        assert task_api("scheduler/" + operation, body, user="bob")["code"] == "creator_only"
    assert task_api("scheduler", user="bob")["tasks"][0] == task
    assert not task_api("scheduler/toggle", body)["task"]["enabled"]
    assert task_api("scheduler/toggle", dict(body, enabled=True))["task"]["enabled"]
    assert task_api("scheduler/delete", body)["status"] == "success"


def test_board_viewer_cannot_change_task_or_decide_approval(task_api):
    task = task_api("tasks", {"prompt": "test"})["task"]
    tid = task["id"]
    board = store.get_task_store()
    approval = board.create_approval(tid, "confirm")
    for operation in ("cancel", "retry", "reply", "update", "delete"):
        body = {"message": "change", "checkpoints": ["change"], "creator_user_id": "bob"}
        assert task_api(f"tasks/{tid}/{operation}", body, user="bob")["code"] == "creator_only"
    view = task_api(f"tasks/{tid}", user="bob")
    assert view["task"]["status"] == "queued" and not view["task"]["checkpoints"]
    assert view["approvals"][0]["creator_user_id"] == "alice"
    path = f"approvals/{approval['id']}/decide"
    assert task_api(path, {"decision": "approve"}, user="bob")["code"] == "creator_only"
    assert board.get_approval(approval["id"])["status"] == "pending"
    assert task_api(f"tasks/{tid}/update", {"checkpoints": ["test"]})["task"]["checkpoints"] == ["test"]


def test_legacy_task_remains_visible_and_read_only(task_api):
    task = store.get_task_store().create_task("old", "test", agent_id="mine")
    assert task_api(f"tasks/{task['id']}")["task"]["title"] == "old"
    assert task_api(f"tasks/{task['id']}/delete", {"creator_user_id": "alice"})["code"] == "creator_only"


def test_chat_cannot_steer_or_stop_another_users_task(task_api):
    task = task_api("tasks", {"prompt": "test"})["task"]
    session = store.task_session_id(task["id"])
    for command in ("/steer change", "/cancel"):
        body = {"session_id": session, "message": command}
        assert task_api("/message", body, user="bob")["code"] == "creator_only"
    # A live run can also be addressed by request ID alone.
    assert task_api("/cancel", {"request_id": session + "_1234abcd"}, user="bob")["code"] == "creator_only"
