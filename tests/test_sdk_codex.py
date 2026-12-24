"""Cover inherited context and tool reads for an external agent with a second owner."""

from dataclasses import replace
from unittest.mock import Mock

import pytest

import config
from agent import registry, users
from agent.admin import AgentAdminService
from agent.external import assets, probe, tools
from agent.external.acp import AcpError
from agent.external.probe import _readable, check
from agent.external.session import ExternalSession, _session_model
from agent.external.spec import parse_spec, spec_from_profile


def test_codex_probes_are_per_connection_and_event(monkeypatch):
    monkeypatch.setattr(probe, "_jobs", {})
    # Finish each job synchronously so duplicate startup calls cannot hide
    # behind the running-job guard.
    monkeypatch.setattr(probe, "threading", Mock(Thread=lambda target, **kw: Mock(start=target)))
    check_once = Mock(return_value={"status": "ready", "reply": "OK"})
    monkeypatch.setattr(probe, "check", check_once)
    first = registry.AgentProfile("a", "A", "a", engine={"preset": "codex", "inherit_core": True})
    second = replace(first, id="b", engine={"preset": "codex", "permission_mode": "read-only"})
    separate = replace(first, id="c", engine={"preset": "codex", "env": {"CODEX_API_KEY": "test-key"}})
    profiles = [
        first,
        second,
        separate,
        replace(first, id="disabled", enabled=False, engine={"preset": "codex", "mode": "other"}),
        replace(first, id="builtin", engine=None),
        replace(first, id="custom", engine={"preset": "codex", "command": ["custom"]}),
    ]
    probe.check_codex_agents(profiles)
    for _ in range(3):
        jobs = probe.current_checks(profiles)
        assert jobs["a"] == jobs["b"] == jobs["sdk:codex"]
        assert jobs["c"]["id"] != jobs["a"]["id"]
        assert "test-key" not in str(jobs) and "reply" not in str(jobs)
    assert check_once.call_count == 2
    probe.check_codex_agents([second])
    assert check_once.call_count == 3
    manual = probe.start_check({"preset": "codex"})
    assert check_once.call_count == 4
    assert probe.current_checks(profiles)["a"]["id"] == manual["id"]


@pytest.mark.parametrize("preset, expected", [("codex", "low"), ("claude-code", None)])
def test_probe_effort_is_codex_only(monkeypatch, preset, expected):
    monkeypatch.setattr("agent.external.probe._missing_program", lambda spec: None)
    monkeypatch.setattr("agent.external.transport.child_env", lambda spec: {})
    efforts = []

    def run(session, text, turn, timeout):
        efforts.append(session._reasoning_effort)
        turn.update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "OK"}})

    monkeypatch.setattr(ExternalSession, "run", run)
    assert check({"preset": preset})["status"] == "ready"
    assert efforts == [expected]


def test_codex_effort_respects_advertised_levels(tmp_path):
    spec = parse_spec({"id": "probe", "preset": "codex"})
    session = ExternalSession(spec, "read-only", str(tmp_path), {}, [], reasoning_effort="low")
    session._session_id = "test-session"
    conn = Mock()
    option = {"id": "reasoning_effort", "currentValue": "high", "options": [{"value": "high"}]}
    session._apply_effort(conn, {"configOptions": [option]})
    conn.request.assert_not_called()
    option["options"].append({"value": "low"})
    conn.request.return_value = {
        "configOptions": [{"category": "model", "currentValue": "test"}, dict(option, currentValue="low")]
    }
    assert _session_model(session._apply_effort(conn, {"configOptions": [option]})) == "test[low]"
    assert conn.request.call_args.args == (
        "session/set_config_option",
        {"sessionId": "test-session", "configId": "reasoning_effort", "value": "low"},
    )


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
