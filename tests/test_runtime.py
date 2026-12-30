from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent import departments, users
from agent.protocol.agent_stream import AgentStreamExecutor
from agent.tools import Edit, Ls, Read, ToolManager, Write
from agent.tools.mcp.mcp_client import McpClientRegistry
from agent.tools.utils.truncate import split_lines
from agent.workspace import project_store
from bridge.context import ContextType
from channel.channel_instances import _parse_channel_type
from channel.discord.discord_channel import DiscordChannel
from channel.slack.slack_channel import SlackChannel
from channel.telegram.telegram_channel import TelegramChannel
from common.atomic_write import write_text_atomic
from config import scoped_conf


def test_channel_config_formats():
    assert _parse_channel_type(" web, slack, ") == ["web", "slack"]
    assert _parse_channel_type([" web", None, {}, "", "slack"]) == ["web", "slack"]


@pytest.mark.parametrize("factory", [DiscordChannel, SlackChannel, TelegramChannel])
def test_group_routing_after_channel_filter(factory):
    channel = object.__new__(factory.__wrapped__)
    channel.bound_agent_id = "helper"
    msg = SimpleNamespace(is_group=True, from_user_id="alice", other_user_id="group")
    with scoped_conf({"group_shared_session": False, "image_create_prefix": ["draw "]}):
        context = channel._compose_context(ContextType.TEXT, "draw lake", msg=msg)
    assert context["bound_agent_id"] == "helper"
    assert context["session_id"] == "alice:group"
    assert context["receiver"] == "group"
    assert context.type == ContextType.IMAGE_CREATE
    assert context.content == "lake"


def test_file_tools_share_project_root(tmp_path):
    config = {"cwd": str(tmp_path), "restrict_to_workspace": True}
    assert Write(config).execute({"path": "note.txt", "content": "one\ntwo\n"}).status == "success"
    assert Ls(config).execute({"path": "."}).status == "success"
    result = Read(config).execute({"path": "note.txt"})
    assert result.status == "success" and "two" in str(result.result)
    assert Edit(config).execute({"path": "note.txt", "oldText": "two", "newText": "three"}).status == "success"
    assert (tmp_path / "note.txt").read_text() == "one\nthree\n"
    assert Read(config).execute({"path": "missing.txt"}).status == "error"
    assert split_lines("one\n\n") == ["one", ""]


def test_native_images_follow_active_model_without_a_tool(tmp_path):
    from PIL import Image

    path = tmp_path / "example.png"
    Image.new("RGB", (2, 2)).save(path)
    query = {"role": "user", "content": [{"type": "text", "text": "[图片: example.png]"}]}
    result = {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "screenshot", "content": str(path)}]}
    model = SimpleNamespace(model="custom-model", bot=SimpleNamespace(supports_vision=False))
    agent = SimpleNamespace(effective_cwd=lambda: str(tmp_path))
    executor = AgentStreamExecutor(agent, model, "", [], messages=[query, result])
    executor.run_user_message = query
    executor._remember_tool_images("screenshot", [str(path)])

    assert executor._prepare_messages() is executor.messages
    model.catalog_model_meta = lambda: {"capabilities": ["text", "vision"]}
    with scoped_conf({"tools": {"vision": {"model": "old-override"}}}):
        prepared = executor._prepare_messages()
    for msg in prepared:
        assert msg["content"][-1]["image_url"]["url"].startswith("data:image/png;base64,")
        assert "vision tool" not in msg["content"][-2]["text"]
    assert len(query["content"]) == len(result["content"]) == 1

    # Cached images must disappear on a text-only fallback or retry.
    model.catalog_model_meta = lambda: {}
    assert executor._prepare_messages() is executor.messages
    model.bot.supports_vision = True
    executor._run_images_disabled = True
    assert executor._prepare_messages() is executor.messages
    assert not executor._images_in_request


def test_guest_images_use_only_validated_attachments(tmp_path, monkeypatch):
    from PIL import Image
    from agent.guest import runtime

    work = tmp_path / "work"
    work.mkdir()
    Image.new("RGB", (2, 2)).save(work / "upload.png")
    Image.new("RGB", (3, 3)).save(tmp_path / "other.png")
    service = runtime.GuestService()
    state = SimpleNamespace(active=True, slug="demo", effective={})
    agent = SimpleNamespace(is_guest=True)
    session = runtime.GuestSession("demo", "session", guard=runtime.PathGuard.build(str(work)))
    service._sessions[("demo", "session")] = session
    monkeypatch.setattr(service, "_ensure_janitor", Mock())
    monkeypatch.setattr(service, "_check_limits", Mock())
    monkeypatch.setattr(service, "_prepare_agent", Mock(return_value=agent))
    monkeypatch.setattr(runtime.store, "add_question", Mock())
    monkeypatch.setattr(runtime.store, "append_message", Mock())

    text = f"[Image: {tmp_path / 'other.png'}]"
    turn = service.begin(state, "visitor", "session", text, ["/work/upload.png", "/other.png"])
    model = SimpleNamespace(model="gpt-4o", bot=object())
    query = {"role": "user", "content": [{"type": "text", "text": turn.message}]}
    executor = AgentStreamExecutor(agent, model, "", [], messages=[query])
    executor.run_user_message = query
    blocks = executor._prepare_messages()[0]["content"]
    assert [b["type"] for b in blocks] == ["text", "text", "image_url"]
    assert blocks[1]["text"].endswith('["/work/upload.png"]')
    service._release(turn)
    assert not agent.image_attachments


def test_in_place_fallback_keeps_exact_bytes(tmp_path, monkeypatch):
    path = tmp_path / "data.txt"
    path.write_bytes(b"before")
    monkeypatch.setattr("common.atomic_write.os.replace", Mock(side_effect=PermissionError()))
    write_text_atomic(path, "甲\r\n乙\n", newline="")
    assert path.read_bytes() == "甲\r\n乙\n".encode()
    assert list(tmp_path.iterdir()) == [path]


def test_bad_json_does_not_get_overwritten(tmp_path, monkeypatch):
    settings = {"agent_workspace": str(tmp_path)}
    (tmp_path / "agents").mkdir()
    projects = tmp_path / "projects.json"
    monkeypatch.setattr(project_store, "_store_file", lambda: str(projects))
    for path, update in [
        (projects, lambda: project_store.register_project(str(tmp_path))),
        (users.users_file(settings), lambda: users.add_user(settings, "New", "new")),
        (departments.departments_file(settings), lambda: departments.add_department(settings, "New")),
    ]:
        path.write_bytes(b'{"broken":')
        with pytest.raises(ValueError, match="Cannot update"):
            update()
        assert path.read_bytes() == b'{"broken":'


def test_department_move_keeps_unique_membership(tmp_path):
    settings = {"agent_workspace": str(tmp_path)}
    first = departments.add_department(settings, "First")
    second = departments.add_department(settings, "Second")
    departments.add_members(settings, first["id"], ["alice", "bob", "alice"])
    departments.add_members(settings, second["id"], ["alice"])
    assert [d["members"] for d in departments.list_departments(settings)] == [["bob"], ["alice"]]


def test_workspace_managers_publish_fully_initialized_instances(monkeypatch):
    monkeypatch.setattr(ToolManager, "_instances", {})
    monkeypatch.setattr("common.state_dir.real_state_root", lambda: "first")
    with ThreadPoolExecutor(max_workers=4) as pool:
        instances = list(pool.map(lambda _: ToolManager(), range(20)))
    assert all(manager._mcp_lock is instances[0]._mcp_lock for manager in instances)
    monkeypatch.setattr("common.state_dir.real_state_root", lambda: "second")
    assert ToolManager()._mcp_lock is not instances[0]._mcp_lock


def test_shutdown_closes_each_pooled_client_once(monkeypatch):
    monkeypatch.setattr(McpClientRegistry, "_instance", None)
    registry = McpClientRegistry()
    first, second = Mock(), Mock()
    registry.put_shared_client(("one",), first)
    registry.put_shared_client(("two",), second)
    registry._clients["same-name"] = second
    registry.shutdown_all()
    registry.shutdown_all()
    first.shutdown.assert_called_once_with()
    second.shutdown.assert_called_once_with()
    assert registry.get_shared_client(("two",)) is None
