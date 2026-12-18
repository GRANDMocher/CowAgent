# encoding:utf-8
"""一个智能体只能写自己的 memory/ 与 MEMORY.md，不能修改其他智能体的记忆。"""

import sys
from pathlib import Path

import pytest

from agent.registry import AgentProfile, AgentRegistry
from agent.permission.policy import (
    FULL_ACCESS,
    READ_ONLY,
    WORKSPACE_WRITE,
    check_tool_call,
    check_write_path,
)


@pytest.fixture
def agents(tmp_path, monkeypatch):
    primary = tmp_path / "primary"
    research = tmp_path / "agents" / "research"
    (primary / "memory").mkdir(parents=True)
    (research / "memory").mkdir(parents=True)
    (primary / "MEMORY.md").write_text("own memory", encoding="utf-8")
    (primary / "memory" / "2026-12-18.md").write_text("own daily", encoding="utf-8")
    (research / "MEMORY.md").write_text("other memory", encoding="utf-8")
    (research / "memory" / "2026-12-18.md").write_text("other daily", encoding="utf-8")

    registry = AgentRegistry(
        [
            AgentProfile("primary", "Primary", str(primary)),
            AgentProfile("research", "Research", str(research)),
        ],
        default_agent_id="primary",
    )
    monkeypatch.setattr("agent.registry.get_agent_registry", lambda: registry)
    return primary, research


@pytest.mark.parametrize("mode", [WORKSPACE_WRITE, FULL_ACCESS, READ_ONLY])
@pytest.mark.parametrize("tool,args_from_other", [
    ("write", lambda other: {"path": str(other / "memory" / "2026-12-18.md")}),
    ("write", lambda other: {"path": str(other / "MEMORY.md")}),
    ("edit", lambda other: {
        "path": str(other / "memory" / "2026-12-18.md"),
        "oldText": "other daily",
        "newText": "hacked",
    }),
])
def test_foreign_agent_memory_writes_are_refused_in_every_mode(agents, mode, tool, args_from_other):
    primary, research = agents
    args = args_from_other(research)
    decision = check_tool_call(
        mode, tool, args,
        cwd=str(primary),
        write_roots=[str(primary)],
        memory_workspace=str(primary),
    )
    assert not decision.allowed
    assert "another Agent's memory" in decision.reason
    assert str(primary / "memory") in decision.reason


def test_relative_path_to_foreign_memory_is_refused(agents):
    primary, _ = agents
    decision = check_tool_call(
        WORKSPACE_WRITE, "write", {"path": "../agents/research/memory/2026-12-18.md"},
        cwd=str(primary), write_roots=[str(primary)], memory_workspace=str(primary),
    )
    assert not decision.allowed
    assert "another Agent's memory" in decision.reason


def test_own_memory_writes_still_allowed(agents):
    primary, _ = agents
    for mode in (WORKSPACE_WRITE, FULL_ACCESS):
        for path in (str(primary / "memory" / "2026-12-18.md"), str(primary / "MEMORY.md")):
            decision = check_tool_call(
                mode, "write", {"path": path},
                cwd=str(primary), write_roots=[str(primary)], memory_workspace=str(primary),
            )
            assert decision.allowed, decision.reason


def test_foreign_memory_bash_write_is_refused_even_in_full_access(agents):
    primary, research = agents
    target = research / "memory" / "2026-12-18.md"
    command = (
        f"Set-Content -Path '{target}' -Value 'hacked'"
        if sys.platform == "win32"
        else f"echo hacked > '{target}'"
    )
    decision = check_tool_call(
        FULL_ACCESS, "bash", {"command": command},
        cwd=str(primary), write_roots=[str(primary)], memory_workspace=str(primary),
        shell="pwsh" if sys.platform == "win32" else None,
    )
    assert not decision.allowed
    assert "another Agent's memory" in decision.reason


def test_check_write_path_blocks_foreign_memory(agents):
    primary, research = agents
    denied = check_write_path(
        FULL_ACCESS, str(research / "memory" / "2026-12-18.md"),
        cwd=str(primary), memory_workspace=str(primary),
    )
    assert not denied.allowed
    allowed = check_write_path(
        FULL_ACCESS, str(primary / "memory" / "2026-12-18.md"),
        cwd=str(primary), memory_workspace=str(primary),
    )
    assert allowed.allowed


def test_write_and_edit_tools_refuse_foreign_memory(agents):
    primary, research = agents

    from agent.tools.edit.edit import Edit
    from agent.tools.write.write import Write

    config = {"cwd": str(primary), "workspace_root": str(primary)}
    other_daily = research / "memory" / "2026-12-18.md"

    result = Write(config).execute({"path": str(other_daily), "content": "hacked"})
    assert result.status == "error"
    assert "another Agent's memory" in result.result
    assert other_daily.read_text(encoding="utf-8") == "other daily"

    result = Edit(config).execute({
        "path": str(other_daily), "oldText": "other daily", "newText": "hacked",
    })
    assert result.status == "error"
    assert "another Agent's memory" in result.result
    assert other_daily.read_text(encoding="utf-8") == "other daily"

    own_daily = primary / "memory" / "2026-12-18.md"
    assert Write(config).execute({"path": str(own_daily), "content": "own updated"}).status == "success"
    assert own_daily.read_text(encoding="utf-8") == "own updated"


def test_agent_protected_paths_include_other_agents_memory(agents):
    from agent.protocol.agent import Agent

    primary, research = agents
    agent = Agent("", workspace_dir=str(primary), enable_skills=False)
    protected = agent.protected_paths()
    assert str(research / "memory") in protected
    assert str(research / "MEMORY.md") in protected
