"""Built-in tool descriptions and read-only source access in the Capabilities view."""

import json
import re
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest

from agent.protocol.agent_stream import build_tools_schema
from agent.prompt.builder import _build_memory_section
from agent.tools import Bash, MemoryGetTool, MemorySearchTool, TaskTool, TimeTool, ToolManager
from bridge.agent_initializer import AgentInitializer
from channel.web.core import _common
from channel.web.web_channel import build_app
from config import conf


@pytest.fixture
def console(tmp_path, monkeypatch):
    # Keep tool switches and MCP discovery away from the user's workspace.
    monkeypatch.setitem(conf(), "agent_workspace", str(tmp_path))
    monkeypatch.setattr(_common, "_check_auth", lambda: True)
    return build_app()


def test_console_shows_model_descriptions(console, monkeypatch):
    # Exclude user-written roles and paths from checks on shipped English text.
    monkeypatch.setattr("agent.plugin.subagent_templates", lambda: {})
    monkeypatch.setattr("common.i18n.get_language", lambda: "en")
    listing = json.loads(console.request("/api/tools").data)["tools"]
    manager = ToolManager()
    tools = [manager.create_tool(item["name"], memory_manager=object()) for item in listing]
    descriptions = {item["name"]: item["description"] for item in listing}
    assert {"time", "memory_search", "memory_get"} <= descriptions.keys()
    for schema in build_tools_schema(tools):
        name = schema["name"]
        assert descriptions[name] == schema["description"]
        summary, _, usage = schema["description"].partition("\n\n")
        assert summary and usage.startswith("Use when "), name
        text = summary if name == "bash" else schema["description"]
        assert not re.search(r"[\u4e00-\u9fff]", text + json.dumps(schema["input_schema"], ensure_ascii=False)), name


def test_runtime_descriptions_follow_context(monkeypatch):
    # The task tool offers different actions during chat, background and scheduled runs.
    monkeypatch.setitem(conf(), "task", {"chat_create": False})
    task = TaskTool()
    assert "create" not in task.description
    for scheduled in (False, True):
        agent = SimpleNamespace(_current_context={"is_task": True, "task_id": 1, "is_scheduled_task": scheduled})
        description = build_tools_schema([task], agent)[0]["description"]
        assert "\n\nUse when " in description and "create" in description
        assert ("end_schedule" in description) == scheduled

    # Both knowledge settings must describe recall and prompt timely persistence.
    for enabled in (False, True):
        monkeypatch.setitem(conf(), "knowledge", enabled)
        for tool in (MemoryGetTool(), MemorySearchTool()):
            assert "\n\nUse when " in tool.description
            assert "before replying" in tool.description and "MEMORY.md" not in tool.description
            assert ("knowledge" in tool.description) == enabled


def test_memory_tool_controls(console, tmp_path, monkeypatch):
    from agent.external.tools import ToolBridge

    # Use a real file in a temporary Agent workspace, without starting an embedding service.
    (tmp_path / "MEMORY.md").write_text("Preference: green", encoding="utf-8")
    manager = SimpleNamespace(config=SimpleNamespace(get_workspace=lambda: tmp_path))
    monkeypatch.setattr("agent.external.assets.memory_manager", lambda _: manager)
    monkeypatch.setattr("channel.web.api.skills._clear_agent_runtimes", lambda: None)
    initializer = AgentInitializer(None, None)
    names = ("memory_search", "memory_get")

    def load(selection, memory=manager):
        tools = initializer._load_tools(str(tmp_path), memory, session_id="test", tool_selection=selection)
        return [tool for tool in tools if tool.name in names]

    def toggle(name, enabled):
        data = json.dumps({"name": name, "enabled": enabled})
        assert json.loads(console.request("/api/tools", method="POST", data=data).data)["status"] == "success"

    for name in names:
        detail = json.loads(console.request(f"/api/tools/content?name={name}").data)
        assert detail["filename"] == name + ".py"
        assert "before replying" in detail["content"]
    assert not load([]) and not load(names, None)
    assert [tool.name for tool in load(["memory_search"])] == ["memory_search"]
    assert {tool.name for tool in load(None)} == set(names)
    toggle("memory_search", False)
    (reader,) = load(names)
    assert reader.name == "memory_get" and reader.memory_manager is manager
    assert "Preference: green" not in reader.execute({"path": "MEMORY.md"}).result
    listing = json.loads(console.request("/api/tools").data)["tools"]
    assert not next(item["enabled"] for item in listing if item["name"] == "memory_search")

    # The external bridge must reject a disabled tool even if the client cached the list.
    external = ToolBridge()
    result = external.handle(str(tmp_path), {"id": 1, "method": "tools/list"})["result"]
    assert [tool["name"] for tool in result["tools"]] == ["memory_get"]
    toggle("memory_get", False)
    assert not load(names)
    call = {"id": 2, "method": "tools/call", "params": {"name": "memory_get", "arguments": {"path": "MEMORY.md"}}}
    assert external.handle(str(tmp_path), call)["result"]["isError"]
    toggle("memory_search", True)
    assert [tool.name for tool in load(names)] == ["memory_search"]


@pytest.mark.parametrize("lang", ["en", "zh"])
def test_memory_prompt_respects_available_tools(lang):
    def prompt(names, mode=None):
        return "\n".join(_build_memory_section(object(), names, lang, permission_mode=mode))

    assert not prompt(["edit", "write"])
    search = prompt(["memory_search", "edit", "write"])
    assert "memory_search" in search and "memory_get" not in search
    assert ("before replying" if lang == "en" else "本轮回复前") in search
    assert "`edit`" not in search and "`write`" not in search
    assert "memory_record" in prompt(["memory_search", "memory_record"])
    read_only = prompt(["memory_get", "edit", "write"], "read-only")
    assert "memory_get" in read_only and "memory_search" not in read_only
    assert "`edit`" not in read_only and "`write`" not in read_only


def test_shell_description_tracks_settings_and_workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(Bash, "_IS_WIN", True)
    shell = Bash()
    assert "cmd.exe" in shell.description and "%NAME%" in shell.description
    monkeypatch.setitem(conf(), "tools", {"bash": {"windows_shell": "pwsh"}})
    shell.set_cwd(str(tmp_path))
    description = build_tools_schema([shell])[0]["description"]
    assert "PowerShell 7" in description and "$env:NAME" in description
    assert "cmd.exe" not in description and str(tmp_path) in description


def test_tool_source_and_companions(console):
    # The "time" tool lives in current_time/current_time.py.
    source = Path(__file__).resolve().parents[1] / "agent" / "tools" / "current_time"
    url = "/api/tools/content?name=" + TimeTool.name
    result = json.loads(console.request(url).data)
    assert result["filename"] == result["files"][0] == "current_time.py"
    assert result["content"] == (source / "current_time.py").read_text(encoding="utf-8")
    assert "__init__.py" in result["files"]
    companion = json.loads(console.request(url + "&path=__init__.py").data)
    assert companion["content"] == (source / "__init__.py").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "name,path",
    [("unknown", ""), ("read", "../write/write.py"), ("read", r"..\write\write.py"), ("read", "config.json")],
)
def test_tool_source_rejects_unlisted_files(console, name, path):
    query = urlencode({"name": name, "path": path})
    result = json.loads(console.request("/api/tools/content?" + query).data)
    assert result["status"] == "error"
    assert "content" not in result


def test_tool_source_requires_login_and_has_no_write_route(console, monkeypatch):
    url = "/api/tools/content?name=read"
    assert console.request(url, method="POST").status.startswith("405")
    monkeypatch.setattr(_common, "_check_auth", lambda: False)
    assert console.request(url).status.startswith("401")
