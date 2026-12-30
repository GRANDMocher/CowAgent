"""Built-in tool descriptions and read-only source access in the Capabilities view."""

import json
import re
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest

from agent.protocol.agent_stream import build_tools_schema
from agent.tools import Bash, MemoryGetTool, MemorySearchTool, TaskTool, TimeTool, ToolManager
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
    tools = [manager.create_tool(item["name"]) for item in listing]
    descriptions = {item["name"]: item["description"] for item in listing}
    assert "time" in descriptions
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

    # Memory tools are supplied separately by the agent with its memory manager.
    for enabled in (False, True):
        monkeypatch.setitem(conf(), "knowledge", enabled)
        for tool in (MemoryGetTool(None), MemorySearchTool(None)):
            assert "\n\nUse when " in tool.description
            assert ("knowledge" in tool.description) == enabled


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
