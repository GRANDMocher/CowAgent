"""Cover inherited context and tool reads for an external agent with a second owner."""

from dataclasses import replace

import pytest

import config
from agent import registry, users
from agent.admin import AgentAdminService
from agent.external import assets, tools
from agent.external.acp import AcpError
from agent.external.probe import _readable
from agent.external.session import ExternalSession
from agent.external.spec import parse_spec, spec_from_profile


def test_codex_missing_native_package(monkeypatch, tmp_path):
    message = (
        "Codex process has exited with code 1:\nfile:///codex.js:108\n"
        "Error: Missing optional dependency @openai/codex-win32-x64\n    at findCodexExecutable"
    )
    assert _readable(message)[0] == "Error: Missing optional dependency @openai/codex-win32-x64"
    spec = parse_spec({"id": "probe", "preset": "codex"})
    session = ExternalSession(spec, "read-only", str(tmp_path), {}, [])
    attempts = []

    def start():
        attempts.append(session._env.get("CODEX_PATH"))
        raise AcpError(message)

    monkeypatch.setattr(session, "_ensure_started", start)
    monkeypatch.setattr("agent.external.session._local_codex", lambda: "local-codex.exe")
    with pytest.raises(AcpError):
        session.ensure_started()
    assert attempts == [None, "local-codex.exe"]
    # An explicit executable must never trigger another fallback.
    with pytest.raises(AcpError):
        session.ensure_started()
    assert attempts == [None, "local-codex.exe", "local-codex.exe"]


def test_codex_owned_context(tmp_path, monkeypatch):
    settings = {"agent_workspace": str(tmp_path)}
    monkeypatch.setattr(config, "config", settings)
    service = AgentAdminService(str(tmp_path / "config.json"), settings)
    users_path = users.users_file(settings)
    users_path.parent.mkdir()
    users_path.write_text('{"users":[{"id":"alice","name":"Alice"}]}', encoding="utf-8")
    service.ensure_user_default_agent("alice")
    service.create_agent(
        "codex",
        "Codex",
        user_id="alice",
        engine={"preset": "codex", "permission_mode": "read-only", "inherit_core": True},
    )
    roster = service._registry(service._load())
    monkeypatch.setattr(registry, "get_agent_registry", lambda: roster)
    monkeypatch.setattr(assets, "_skills_context", lambda _: "")
    monkeypatch.setattr(assets, "_publish_rules", lambda _: "")
    spec = spec_from_profile(roster.get("codex"))
    owner = roster.default_for_user("alice").workspace_path
    for filename in ("AGENT.md", "RULE.md", "MEMORY.md"):
        (owner / filename).write_text(f"Alice {filename}", encoding="utf-8")
        (tmp_path / filename).write_text("other owner's content", encoding="utf-8")
    users.user_profile_file(settings, "alice").write_text("Alice profile", encoding="utf-8")
    library = tmp_path / "knowledge"
    library.mkdir(exist_ok=True)
    (library / "index.md").write_text("shared index", encoding="utf-8")
    (library / "guide.md").write_text("shared guide", encoding="utf-8")

    context = assets.session_context(spec)
    for expected in ("Alice AGENT.md", "Alice RULE.md", "Alice MEMORY.md", "Alice profile", "shared index"):
        assert expected in context
    assert "other owner's content" not in context
    assert assets.memory_root(replace(spec, user_id="unknown")) == ""
    assert "shared index" not in assets.session_context(replace(spec, share_assets=False))

    root = assets.memory_root(spec)
    bridge = tools.ToolBridge()
    search = bridge.handle(
        root,
        {"id": 1, "method": "tools/call", "params": {"name": "memory_search", "arguments": {"query": "guide"}}},
    )["result"]
    assert not search["isError"] and "guide.md" in search["content"][0]["text"]
    for path, expected in (("MEMORY.md", "Alice MEMORY.md"), ("knowledge/guide.md", "shared guide")):
        result = bridge.handle(
            root,
            {
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "memory_get",
                    "arguments": {"path": path},
                },
            },
        )["result"]
        assert not result["isError"] and expected in result["content"][0]["text"]

    (owner / "RULE.md").write_text("updated rule", encoding="utf-8")
    assert "updated rule" in assets.session_context(spec)
    inherited = service.read_core_file("codex", "RULE.md")
    assert inherited["content"] == "updated rule"
    service.write_core_file("codex", "RULE.md", "", inherited["revision"], user_id="alice")
    assert "updated rule" not in assets.session_context(spec)
    assert (owner / "RULE.md").read_text(encoding="utf-8") == "updated rule"
