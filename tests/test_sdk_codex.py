"""Codex checks, role-specific initial files, and shared assets."""

import json
import threading
from dataclasses import replace
from unittest.mock import Mock

import pytest

import config
from agent import registry, user_settings, users
from agent.admin import AgentAdminService
from agent.external import assets, codex, probe, tools
from agent.external.acp import AUTH_REQUIRED, METHOD_NOT_FOUND, PROTOCOL_VERSION, AcpError
from agent.external.probe import _readable, check
from agent.external.session import ExternalSession
from agent.external.spec import parse_spec, spec_from_profile


@pytest.fixture
def usage_cli(monkeypatch):
    env = {"CODEX_HOME": "sdk-home", "CODEX_PATH": "local-codex"}
    monkeypatch.setattr("agent.external.transport.child_env", lambda spec: env)
    factory = Mock()
    monkeypatch.setattr(codex, "AcpConnection", factory)
    return factory


def test_codex_is_sdk_only():
    from channel.web.core.providers import PROVIDER_MODELS
    from cli.cli import main

    assert "codex" not in PROVIDER_MODELS
    assert "openai" in PROVIDER_MODELS
    assert "codex" not in main.commands
    assert "login" in main.commands
    assert parse_spec({"id": "writer", "preset": "codex"}).preset == "codex"


@pytest.mark.parametrize("cancel", [False, True])
def test_device_sign_in_uses_sdk_cli(usage_cli, cancel):
    setup = codex.CodexSetup()
    cli = usage_cli.return_value

    def request(method, params, timeout):
        if method == "account/login/start":
            assert params == {"type": "chatgptDeviceCode"}
            if cancel:
                setup.dispatch("cancel")
            else:
                notify = usage_cli.call_args.kwargs["on_notification"]
                notify("account/login/completed", {"loginId": "other", "success": False})
                notify("account/login/completed", {"loginId": "test", "success": True})
            return {"loginId": "test", "verificationUrl": "https://auth.openai.com/device", "userCode": "test"}
        return {}

    cli.request.side_effect = request
    setup._state = {"phase": "starting"}
    setup._run()
    assert setup.dispatch("status") == {"phase": "idle", "signed_in": not cancel}
    assert usage_cli.call_args.kwargs["env"]["CODEX_HOME"] == "sdk-home"
    methods = [call.args[0] for call in cli.request.call_args_list]
    assert methods == ["initialize", "account/login/start"] + (["account/login/cancel"] if cancel else [])
    cli.close.assert_called_once()


def test_sdk_usage_reads_only_plan_and_remaining_limits(usage_cli, monkeypatch):
    from channel.web.api.agents import _engine_action

    monkeypatch.setattr(probe, "_jobs", {})
    monkeypatch.setattr(probe, "threading", Mock(Thread=lambda target, **kw: Mock(start=target)))
    cli = usage_cli.return_value
    cli.request.side_effect = [
        {},
        {"account": {"type": "chatgpt", "planType": "plus", "email": "private@example.org"}},
        {
            "rateLimits": {"primary": {"usedPercent": 99}},
            "rateLimitsByLimitId": {
                "codex": {
                    "primary": {"windowDurationMins": 300, "usedPercent": 40, "resetsAt": 1800000000},
                    "secondary": {"windowDurationMins": 10080, "usedPercent": 0},
                    "credits": {"balance": "private"},
                }
            },
        },
    ]
    job = _engine_action("codex_usage", {"engine": {"command": ["ignored"]}}, None)
    assert job["result"] == {
        "status": "ready",
        "plan": "plus",
        "windows": [
            {"minutes": 300, "remaining": 60, "resets_at": 1800000000},
            {"minutes": 10080, "remaining": 100, "resets_at": None},
        ],
    }
    assert usage_cli.call_args.args[0] == ["local-codex", "app-server", "--listen", "stdio://"]
    assert usage_cli.call_args.kwargs["env"]["CODEX_HOME"] == "sdk-home"
    assert [call.args[0] for call in cli.request.call_args_list] == [
        "initialize",
        "account/read",
        "account/rateLimits/read",
    ]
    assert cli.request.call_args_list[1].args[1] == {"refreshToken": False}
    cli.notify.assert_called_once_with("initialized", {})
    cli.close.assert_called_once()
    assert probe.current_checks([]) == {}


@pytest.mark.parametrize(
    "info, expected",
    [
        ({"account": None, "requiresOpenaiAuth": True}, "needs_login"),
        ({"account": {"type": "apiKey"}}, "unsupported"),
        ({}, "error"),
    ],
)
def test_sdk_usage_without_subscription(usage_cli, info, expected):
    cli = usage_cli.return_value
    cli.request.side_effect = [{}, info]
    assert probe.codex_usage()["status"] == expected
    assert cli.request.call_count == 2
    cli.close.assert_called_once()


def test_sdk_usage_partial_result(usage_cli):
    cli = usage_cli.return_value
    cli.request.side_effect = [{}, {"account": {"type": "chatgpt", "planType": "pro"}}, AcpError("private error")]
    assert probe.codex_usage() == {"status": "error", "plan": "pro", "windows": []}
    cli.close.assert_called_once()
    limits = {"primary": {"usedPercent": 101}, "secondary": {"usedPercent": None}}
    assert probe._usage_windows({"rateLimits": limits}) == [{"minutes": None, "remaining": 0, "resets_at": None}]


def test_codex_probes_are_per_connection_and_event(monkeypatch):
    monkeypatch.setattr(probe, "_jobs", {})
    # Finish each job synchronously so duplicate startup calls cannot hide
    # behind the running-job guard.
    monkeypatch.setattr(probe, "threading", Mock(Thread=lambda target, **kw: Mock(start=target)))
    check_once = Mock(return_value={"status": "ready"})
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


@pytest.fixture
def adapter(monkeypatch):
    monkeypatch.setattr(probe, "_missing_program", lambda spec: None)
    monkeypatch.setattr("agent.external.transport.child_env", lambda spec: dict(spec.env))
    monkeypatch.setattr(ExternalSession, "_argv", lambda self: self.spec.command)
    factory = Mock()
    monkeypatch.setattr("agent.external.session.AcpConnection", factory)
    return factory


@pytest.mark.parametrize(
    "response, expected",
    [
        ({"state": "authenticated", "accounts": [{"email": "private@example.org"}]}, "ready"),
        ({"state": "not_required"}, "ready"),
        ({"state": "unauthenticated"}, "needs_login"),
        ({"state": "unknown"}, "unverified"),
        ({}, "unverified"),
        (AcpError("unsupported", METHOD_NOT_FOUND), "unverified"),
        (TimeoutError(), "unverified"),
        (AcpError("please authenticate", AUTH_REQUIRED), "needs_login"),
        (AcpError("connection closed"), "error"),
    ],
)
def test_codex_silent_check(adapter, response, expected, monkeypatch):
    monkeypatch.setattr("agent.external.session.AUTH_STATUS_TIMEOUT", 0.02)
    conn = adapter.return_value
    init = {
        "protocolVersion": PROTOCOL_VERSION,
        "agentInfo": {"title": "Codex"},
        "agentCapabilities": {"auth": {"status": {}}},
    }
    conn.request.side_effect = [init, response]
    result = check({"preset": "codex", "env": {"CODEX_HOME": "test-home"}})
    assert adapter.call_args.kwargs["env"]["CODEX_HOME"] == "test-home"
    assert result["status"] == expected
    assert result["agent"] == init["agentInfo"]
    assert "private@example.org" not in str(result) and "reply" not in result
    if expected == "needs_login":
        assert result["sign_in"] == "chatgpt"
    assert [call.args[0] for call in conn.request.call_args_list] == ["initialize", "auth/status"]
    conn.begin.assert_not_called()
    conn.close.assert_called_once()


@pytest.mark.parametrize("state, expected", [("authenticated", "ready"), ("unauthenticated", "needs_login")])
def test_codex_delayed_auth_update(adapter, state, expected, monkeypatch):
    monkeypatch.setattr("agent.external.session.AUTH_STATUS_TIMEOUT", 2.0)
    conn = adapter.return_value
    init = {"protocolVersion": PROTOCOL_VERSION, "agentCapabilities": {"auth": {"status": {}}}}

    def publish():
        notify = adapter.call_args.kwargs["on_notification"]
        notify("auth/status_update", {"state": state, "accounts": [{"email": "private@example.org"}]})

    timer = threading.Timer(0.02, publish)

    def request(method, params, timeout):
        if method == "initialize":
            return init
        notify = adapter.call_args.kwargs["on_notification"]
        notify("auth/status_update", {"state": "unknown"})
        timer.start()
        return {"state": "unknown"}

    conn.request.side_effect = request
    try:
        result = check({"preset": "codex"})
        assert result["status"] == expected
        assert "private@example.org" not in str(result)
        assert [call.args[0] for call in conn.request.call_args_list] == ["initialize", "auth/status"]
        conn.begin.assert_not_called()
        conn.close.assert_called_once()
    finally:
        timer.cancel()


@pytest.mark.parametrize("preset", ["codex", "claude-code", "gemini"])
def test_no_auth_capability_stops_after_handshake(adapter, preset):
    conn = adapter.return_value
    conn.request.return_value = {"protocolVersion": PROTOCOL_VERSION, "authMethods": [{"id": "login"}]}
    assert check({"preset": preset})["status"] == "unverified"
    conn.request.assert_called_once()
    assert conn.request.call_args.args[0] == "initialize"
    conn.begin.assert_not_called()
    conn.close.assert_called_once()


def test_failed_handshake_and_missing_program(adapter, monkeypatch):
    conn = adapter.return_value
    conn.request.return_value = {"protocolVersion": -1}
    assert check({"preset": "codex"})["status"] == "error"
    conn.close.assert_called_once()
    monkeypatch.setattr(probe, "_missing_program", lambda spec: "codex-acp")
    assert check({"preset": "codex"})["status"] == "not_installed"
    adapter.assert_called_once()


def codex_handshake() -> dict:
    caps: dict = {"resume": {}, "systemPrompt": {}, "_meta": {"ephemeral": {}}}
    return {"protocolVersion": PROTOCOL_VERSION, "agentCapabilities": {"sessionCapabilities": caps}}


def test_codex_chat_uses_only_ephemeral_sessions(adapter, tmp_path, monkeypatch):
    from agent.external import resume

    recall, remember = Mock(return_value="old-visible-thread"), Mock()
    monkeypatch.setattr(resume, "recall", recall)
    monkeypatch.setattr(resume, "remember", remember)
    conn = adapter.return_value
    modes = {"currentModeId": "read-only", "availableModes": [{"id": "read-only"}]}
    conn.request.side_effect = [codex_handshake(), {"sessionId": "chat", "modes": modes}]
    spec = parse_spec({"id": "chat", "preset": "codex"})
    session = ExternalSession(spec, "read-only", str(tmp_path), {}, [])
    try:
        session.ensure_started()
        session.ensure_started()
        assert session.alive
        assert [call.args[0] for call in conn.request.call_args_list] == ["initialize", "session/new"]
        assert conn.request.call_args.args[1]["_meta"] == {"codex": {"ephemeral": True}}
        recall.assert_not_called()
        remember.assert_not_called()
    finally:
        session.close()


def test_codex_does_not_fall_back_to_persistent_chat(adapter, tmp_path):
    conn = adapter.return_value
    conn.request.return_value = {"protocolVersion": PROTOCOL_VERSION}
    spec = parse_spec({"id": "chat", "preset": "codex"})
    session = ExternalSession(spec, "read-only", str(tmp_path), {}, [])
    with pytest.raises(AcpError, match="ephemeral"):
        session.ensure_started()
    assert [call.args[0] for call in conn.request.call_args_list] == ["initialize"]
    conn.begin.assert_not_called()
    conn.close.assert_called_once()


def test_other_engines_keep_resuming_saved_sessions(adapter, tmp_path, monkeypatch):
    from agent.external import resume

    monkeypatch.setattr(resume, "recall", lambda *args, **kwargs: "saved")
    spec = parse_spec({"id": "other", "command": ["custom-acp"]})
    session = ExternalSession(spec, "read-only", str(tmp_path), {}, [])
    conn = adapter.return_value
    conn.request.side_effect = [
        {"protocolVersion": PROTOCOL_VERSION, "agentCapabilities": {"sessionCapabilities": {"resume": {}}}},
        {},
    ]
    try:
        session.ensure_started()
        method, params = conn.request.call_args.args
        assert session.resumed and method == "session/resume"
        assert params["sessionId"] == "saved" and "_meta" not in params
    finally:
        session.close()


@pytest.mark.parametrize("kind", ["agent", "avatar", "default"])
def test_reversible_engine_preserves_workspace(tmp_path, monkeypatch, kind):
    settings = {"agent_workspace": str(tmp_path)}
    monkeypatch.setattr(config, "config", settings)
    service = AgentAdminService(str(tmp_path / "config.json"), settings)
    if kind == "default":
        agent_id = service._registry(service._load()).default_agent_id
    else:
        agent_id = "test"
        service.create_agent(agent_id, "Test", kind=kind, skills=[])
        service.update_agent(agent_id, model="original", bot_type="custom:local")
    before = service._registry(service._load()).get(agent_id)
    persona = "AVATAR.md" if kind == "avatar" else "AGENT.md"
    for name in (persona, "RULE.md", "MEMORY.md"):
        (before.workspace_path / name).write_text("original " + name, encoding="utf-8")
    service.update_agent(agent_id, engine={"preset": "codex"})
    sdk = service._registry(service._load()).get(agent_id)
    spec = spec_from_profile(sdk)
    assert assets.memory_root(spec) == before.workspace
    assert all("original " + name in assets._core_files(spec) for name in (persona, "RULE.md"))
    assert "original MEMORY.md" not in assets._core_files(spec)
    service.update_agent(agent_id, engine=None)
    restored = service._registry(service._load()).get(agent_id)
    assert restored.to_dict() == before.to_dict()
    assert (restored.workspace_path / "MEMORY.md").read_text(encoding="utf-8") == "original MEMORY.md"


def test_sdk_default_can_use_api_without_replacing_login():
    from agent import external

    engine = {"preset": "codex", "env": {"CODEX_HOME": "agent-home"}, "permission_mode": "read-only"}
    profile = registry.AgentProfile("writer", "Writer", "writer", engine=engine)
    pin = {"provider": "openai", "model": "api-model"}
    assert external.owner_engine(profile, "chat", pin) is None
    assert external.owner_engine(profile, "chat", {**pin, "members": ["other"]}) is profile
    assert external.owner_engine(profile, "chat", {}) is profile
    assert external.owner_engine(profile, "chat", {"provider": "sdk", "model": "codex"}) is profile
    assert profile.engine == engine


@pytest.fixture
def codex_runtime(tmp_path, monkeypatch):
    from agent import external
    from agent.external import resume, transport
    from agent.workspace import session_prefs

    monkeypatch.setattr(config, "config", {"agent_permission_mode": "workspace-write"})
    monkeypatch.setattr(session_prefs, "_store_file", lambda: str(tmp_path / "prefs.json"))
    monkeypatch.setattr(resume, "_file", lambda: str(tmp_path / "resume.json"))
    monkeypatch.setattr(assets, "session_context", lambda spec: "same persona")
    monkeypatch.setattr(assets, "publish_dir", lambda spec: "")
    monkeypatch.setattr(assets, "user_profile_dir", lambda spec: "")
    monkeypatch.setattr(assets, "memory_root", lambda spec: "")
    monkeypatch.setattr(transport, "default_cwd", lambda *_: str(tmp_path))
    runtime = transport.ExternalAgentTransport()
    monkeypatch.setattr(external, "_transport", runtime)
    yield runtime
    runtime.pool.close_all()


@pytest.mark.parametrize("pinned", [True, False])
def test_codex_follows_chat_permissions_on_reconnect(adapter, tmp_path, pinned, codex_runtime):
    from agent import external
    from agent.external import transport
    from agent.multiagent.transport import MODE_SPEAK, InvokeRequest
    from agent.workspace import session_prefs

    runtime = codex_runtime
    engine = None if pinned else {"preset": "codex", "permission_mode": "read-only"}
    profile = registry.AgentProfile("writer", "Writer", str(tmp_path), engine=engine)
    if pinned:
        session_prefs.set_prefs("chat", profile.id, provider="sdk", model="codex")
    conn = adapter.return_value
    applied = []
    modes = ["workspace-write", "agent-full-access", "read-only"]

    def request(method, params, timeout):
        if method == "initialize":
            return codex_handshake()
        if method == "session/set_mode":
            assert params["sessionId"] == "thread"
            applied.append(params["modeId"])
            return {}
        assert method == "session/new" and params["_meta"]["codex"]["ephemeral"] is True
        return {
            "sessionId": "thread",
            "modes": {
                "currentModeId": applied[-1] if applied else "read-only",
                "availableModes": [{"id": mode} for mode in modes],
            },
        }

    conn.request.side_effect = request
    conn.begin.return_value.value.return_value = {"stopReason": "end_turn"}
    for permission in (None, "full-access", "read-only", None):
        session_prefs.set_prefs("chat", profile.id, permission=permission)
        owner = external.owner_engine(profile, "chat")
        mode = external.session_mode("chat", profile.id)
        turn = InvokeRequest(
            "turn",
            profile.id,
            "hello",
            profile.id,
            profile.name,
            "chat",
            (),
            0,
            mode=MODE_SPEAK,
            permission_mode=mode,
        )
        assert external.invoke_owner(owner, turn).ok
        assert runtime.pool.sessions()[0].mode == (permission or "workspace-write")
    assert applied == [*modes, "workspace-write"]
    # An adapter that rejects a downgrade must never run in the old mode.
    conn.request.side_effect = [
        codex_handshake(),
        {"modes": {"currentModeId": "workspace-write", "availableModes": [{"id": "read-only"}]}},
        AcpError("permission change refused"),
    ]
    assert not external.invoke_owner(owner, replace(turn, permission_mode="read-only")).ok
    assert conn.begin.call_count == 4
    if not pinned:
        assert transport.effective_mode(spec_from_profile(profile), "full-access") == "read-only"


@pytest.mark.parametrize("stop_at", ["startup", "streaming", "finishing", "unresponsive"])
def test_web_cancel_stops_sdk_turn(adapter, codex_runtime, tmp_path, monkeypatch, stop_at):
    from agent.external import session
    from agent.protocol import get_cancel_registry
    from agent.workspace import session_prefs
    from bridge.agent_bridge import AgentBridge
    from bridge.context import Context
    from bridge.reply import ReplyType
    from channel.web.core import channel

    # Exercise the Web channel's AgentBridge route, including a per-chat SDK pin.
    pinned = stop_at in ("streaming", "finishing")
    engine = None if pinned else {"preset": "codex"}
    owner = registry.AgentProfile("writer", "Writer", str(tmp_path), engine=engine)
    if pinned:
        session_prefs.set_prefs("chat", owner.id, provider="sdk", model="codex")
    bridge = object.__new__(AgentBridge)
    bridge.agent_registry = Mock(default_agent_id="default")
    bridge.agent_registry.get.return_value = owner
    monkeypatch.setattr(registry, "get_agent_registry", lambda: bridge.agent_registry)
    bridge.route_context = Mock(return_value=owner.id)
    bridge._persist_messages = Mock()
    bridge._shared_history = Mock(return_value=[])
    monkeypatch.setattr("bridge.bridge.Bridge", lambda: Mock(get_agent_bridge=lambda: bridge))
    web = channel.WebChannel()
    monkeypatch.setattr(web, "request_to_agent", {"req": owner.id})
    monkeypatch.setattr(web, "request_to_session", {"req": "chat"})
    monkeypatch.setattr(web, "sse_streams", {"req": object()})
    monkeypatch.setattr(web, "_publish_sse_event", Mock())
    monkeypatch.setattr(web, "_fetch_latest_pair_seqs", lambda *_: {})
    monkeypatch.setattr(web, "_maybe_dispatch_auto_tts", lambda *_: False)
    monkeypatch.setattr(channel, "_get_workspace_root", lambda *_: str(tmp_path))
    monkeypatch.setattr(channel, "web", Mock())
    channel.web.data.return_value = json.dumps({"request_id": "req", "session_id": "chat"})
    context = Context(
        kwargs={
            "session_id": "chat",
            "request_id": "req",
            "channel_type": "web",
            "agent_id": owner.id,
            "on_event": web._make_sse_callback("req"),
        }
    )
    monkeypatch.setattr(session, "CANCEL_GRACE", 0)
    conn = adapter.return_value
    stopped = []

    def cancel():
        stopped.append(json.loads(web.cancel_request())["cancelled"])

    def request(method, params, timeout):
        if method == "initialize":
            return codex_handshake()
        if stop_at == "startup":
            cancel()
        modes = {"currentModeId": "workspace-write", "availableModes": [{"id": "workspace-write"}]}
        return {"sessionId": "thread", "modes": modes}

    def emit(text):
        update = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}
        adapter.call_args.kwargs["on_notification"]("session/update", {"sessionId": "thread", "update": update})

    def begin(method, params):
        emit("partial")
        cancel()
        emit("late")
        # Either the final response raced cancellation or we must interrupt the pending call.
        return Mock(wait=Mock(side_effect=[stop_at == "finishing", stop_at != "unresponsive"]))

    conn.request.side_effect = request
    conn.begin.side_effect = begin
    conn.notify.side_effect = lambda *_: emit("after cancel")
    cancels = get_cancel_registry()
    other = cancels.register("other::req", session_id="other::chat")
    try:
        reply = bridge.agent_reply("question", context)
        assert stopped == [1] and not other.is_set()
    finally:
        cancels.unregister("other::req")
    assert reply.type == ReplyType.TEXT and reply.cancelled
    assert reply.content == ("_(Cancelled)_" if stop_at == "startup" else "partial")
    assert not cancels.has_active("writer::chat") and cancels.get_event("writer::req") is None
    assert not codex_runtime.pool.sessions()[0].exchanges()
    web.send(reply, context)
    events = [call.args[1] for call in web._publish_sse_event.call_args_list]
    assert any(event["type"] == "cancelled" for event in events)
    assert [event["type"] for event in events[-2:]] == ["done", "stream_end"]
    assert "late" not in str(events) and "after cancel" not in str(events)
    history = bridge._persist_messages.call_args.args[1]
    assert history[-1]["content"][0]["text"] == "_(Cancelled by user)_"
    assert "late" not in str(history) and "after cancel" not in str(history)
    if stop_at == "startup":
        conn.begin.assert_not_called()
    elif stop_at != "finishing":
        conn.notify.assert_called_once_with("session/cancel", {"sessionId": "thread"})
    if stop_at == "unresponsive":
        conn.close.assert_called_once()
    else:

        def next_prompt(method, params):
            emit("next")
            return Mock(wait=lambda _: True, value=lambda: {})

        conn.begin.side_effect = next_prompt
        followup = bridge.agent_reply("continue", context)
        assert followup.content == "next" and not followup.cancelled


def test_session_switch_keeps_transcript_and_identity(adapter, tmp_path, monkeypatch):
    from agent import external, memory
    from agent.chat.service import ChatService
    from agent.external import resume, transport
    from agent.memory.conversation_store import ConversationStore
    from agent.protocol import get_cancel_registry
    from agent.workspace import session_prefs
    from bridge.agent_bridge import AgentBridge
    from bridge.agent_initializer import AgentInitializer
    from channel.web.api import sessions

    settings = {"agent_workspace": str(tmp_path), "bot_type": "openai", "model": "api-model"}
    monkeypatch.setattr(config, "config", settings)
    service = AgentAdminService(str(tmp_path / "config.json"), settings)
    service.create_agent("writer", "Writer")
    roster = service._registry(service._load())
    owner = roster.get("writer")
    (owner.workspace_path / "AGENT.md").write_text("writer persona", encoding="utf-8")
    (owner.workspace_path / "MEMORY.md").write_text("writer memory", encoding="utf-8")
    (tmp_path / "MEMORY.md").write_text("private default memory", encoding="utf-8")
    monkeypatch.setattr(registry, "get_agent_registry", lambda: roster)
    monkeypatch.setattr(session_prefs, "_store_file", lambda: str(tmp_path / "prefs.json"))
    monkeypatch.setattr(resume, "_file", lambda: str(tmp_path / "resume.json"))
    monkeypatch.setattr(assets, "_skills_context", lambda _: "")
    monkeypatch.setattr(assets, "_publish_rules", lambda _: "")
    monkeypatch.setattr(assets, "publish_dir", lambda _: "")
    monkeypatch.setattr(assets, "write_back", Mock())
    monkeypatch.setattr(sessions, "_require_auth", lambda: None)
    monkeypatch.setattr(sessions, "web", Mock())
    monkeypatch.setattr(sessions, "_session_model_catalog", lambda: [])
    store = ConversationStore(tmp_path / "test.db", owner.id)
    monkeypatch.setattr(memory, "get_conversation_store", lambda root: store if root == owner.workspace else None)
    ab = Mock(
        agent_registry=roster,
        _cancel_key=AgentBridge._cancel_key,
        _attribute_to_speaker=AgentBridge._attribute_to_speaker,
    )
    ab._resolve_agent_id.return_value = owner.id
    ab.get_cached_agent.return_value = None
    monkeypatch.setattr("bridge.bridge.Bridge", lambda: Mock(get_agent_bridge=lambda: ab))
    runtime = transport.ExternalAgentTransport()
    monkeypatch.setattr(external, "_transport", runtime)
    chat = ChatService(ab)
    sid = "shared-id"

    def api_executor(messages, **kwargs):
        start = len(messages)

        def run(query):
            messages.extend(
                [
                    {"role": "user", "content": [{"type": "text", "text": query}]},
                    {"role": "assistant", "content": [{"type": "text", "text": "API answer"}]},
                ]
            )

        return Mock(messages=messages, run_start_index=lambda: start, run_stream=run, run_usage=None)

    monkeypatch.setattr("agent.protocol.agent_stream.AgentStreamExecutor", api_executor)
    api = Mock(agent_id=owner.id, workspace_dir=owner.workspace, tools=[], messages=[], messages_lock=threading.Lock())
    ab.get_agent.return_value = api

    def select(provider, model):
        sessions.web.data.return_value = json.dumps({"agent": owner.id, "provider": provider, "model": model})
        return json.loads(sessions.SessionSettingsHandler().POST(sid))

    assert select("sdk", "not-a-preset")["status"] == "error"
    assert not session_prefs.get_prefs(sid, owner.id)
    chat.run("earlier API turn", sid, Mock(), agent_id=owner.id)
    key = AgentBridge._cancel_key(owner.id, sid, roster.default_agent_id)
    cancels = get_cancel_registry()
    cancels.register(key, session_id=key)
    try:
        assert select("sdk", "codex")["code"] == "engine_busy"
        assert not session_prefs.get_prefs(sid, owner.id)
    finally:
        cancels.unregister(key)
    session_prefs.set_prefs(sid, owner.id, permission="read-only")
    state = select("sdk", "codex")["model"]
    assert state["provider"] == "sdk" and state["source"] == "session"
    assert state["providers"][0]["labels"]["codex"] == "Codex SDK"
    assert not owner.engine and not session_prefs.get_prefs(sid, roster.default_agent_id)
    assert external.owner_engine(owner, "different") is None
    assert external.owner_engine(owner, sid, dict(session_prefs.get_prefs(sid, owner.id), members=["other"])) is None
    conn = adapter.return_value
    startup = [
        codex_handshake(),
        {"sessionId": "sdk-chat", "modes": {"currentModeId": "read-only", "availableModes": [{"id": "read-only"}]}},
    ]
    conn.request.side_effect = startup * 2

    def reply(method, params):
        update = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "SDK answer"}}
        notify = adapter.call_args.kwargs["on_notification"]
        notify("session/update", {"sessionId": params["sessionId"], "update": update})
        return Mock(wait=lambda *_: True, value=lambda: {"stopReason": "end_turn"})

    conn.begin.side_effect = reply
    chat.run("continue", sid, Mock(), agent_id=owner.id)
    prompt = conn.request.call_args.args[1]["systemPrompt"]["content"][0]["text"]
    assert "writer persona" in prompt and "writer memory" not in prompt and "private default memory" not in prompt
    assert "earlier API turn" in conn.begin.call_args.args[1]["prompt"][0]["text"]
    # Losing the ephemeral thread must not lose the last exchange in CowAgent.
    runtime.pool.sessions()[0].close()
    chat.run("after reconnect", sid, Mock(), agent_id=owner.id)
    assert conn.request.call_args.args[0] == "session/new"
    assert conn.request.call_args.args[1]["_meta"]["codex"]["ephemeral"] is True
    replay = conn.begin.call_args.args[1]["prompt"][0]["text"]
    assert "continue" in replay and "SDK answer" in replay and "after reconnect" in replay
    assert select("openai", "api-model")["model"]["provider"] == "openai"
    assert chat._engine_peer(owner.id, sid) is None
    assert not runtime.pool.sessions()
    assert ab.clear_session.call_count == 2
    # No verified migration exists for this legacy workspace. A retired session must not replay its transcript.
    assets.write_back.assert_not_called()
    api.messages = []
    AgentInitializer(None, ab)._restore_conversation_history(api, sid, owner.workspace, owner.id)
    assert api.messages[-1]["content"][0]["text"] == "SDK answer"
    chat.run("back on API", sid, Mock(), agent_id=owner.id)
    assert [m["content"][0]["text"] for m in store.load_messages(sid)] == [
        "earlier API turn",
        "API answer",
        "continue",
        "SDK answer",
        "after reconnect",
        "SDK answer",
        "back on API",
        "API answer",
    ]
    assert select(None, None)["model"]["source"] == "global"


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
    settings = {"agent_workspace": str(tmp_path), "agent_default_files": {"AGENT.md": "other user's template"}}
    monkeypatch.setattr(config, "config", settings)
    service = AgentAdminService(str(tmp_path / "config.json"), settings)
    users_path = users.users_file(settings)
    users_path.parent.mkdir()
    users_path.write_text('{"users":[{"id":"alice","name":"Alice"}]}', encoding="utf-8")
    service.ensure_user_default_agent("alice")
    initial = {"AGENT.md": "Alice identity", "RULE.md": "Alice rule", "MEMORY.md": "Initial notes"}
    overlay = user_settings.user_config_file(settings, "alice")
    overlay.parent.mkdir(parents=True, exist_ok=True)
    overlay.write_text(json.dumps({"agent_default_files": initial}), encoding="utf-8")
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
    assert "Initial notes" not in context and "Alice MEMORY.md" not in context
    for expected in ("Alice identity", "Alice rule", "Alice profile", "shared index"):
        assert expected in context
    for unexpected in ("other owner's content", "other user's template", "Alice AGENT.md", "Alice RULE.md"):
        assert unexpected not in context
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
        if path == "MEMORY.md":
            assert result["isError"] and expected not in result["content"][0]["text"]
        else:
            assert not result["isError"] and expected in result["content"][0]["text"]

    # New workspaces keep their initial snapshot. Legacy SDK workspaces
    # without local files use the owner's template until first saved.
    overlay.write_text(json.dumps({"agent_default_files": {"RULE.md": "new template"}}), encoding="utf-8")
    assert service.read_core_file("codex", "RULE.md")["content"] == "Alice rule"
    (roster.get("codex").workspace_path / "RULE.md").unlink()
    missing = service.read_core_file("codex", "RULE.md")
    assert not missing["exists"] and missing["content"] == "new template"
    assert "new template" in assets.session_context(spec)
    service.write_core_file("codex", "RULE.md", "", missing["revision"], user_id="alice")
    assert "new template" not in assets.session_context(spec)
    assert (owner / "RULE.md").read_text(encoding="utf-8") == "Alice RULE.md"


@pytest.mark.parametrize("kind", ["agent", "avatar"])
def test_sdk_role_initial_files(tmp_path, monkeypatch, kind):
    from agent.prompt.workspace import default_file_templates

    settings = {
        "agent_workspace": str(tmp_path),
        "agent_default_files": {"AGENT.md": "assistant", "BOOTSTRAP.md": "guide"},
        "avatar_default_files": {"AVATAR.md": "twin", "RULE.md": "twin rules", "MEMORY.md": "twin notes"},
    }
    monkeypatch.setattr(config, "config", settings)
    service = AgentAdminService(str(tmp_path / "config.json"), settings)
    service.create_agent("sdk", "SDK", engine={"preset": "codex"}, kind=kind)
    profile = service._registry(service._load()).get("sdk")
    assert profile.kind == kind and profile.engine["preset"] == "codex"
    files = default_file_templates(kind)
    files.update(settings[f"{kind}_default_files"])
    files.pop("MEMORY.md", None)  # Legacy overrides never seed memory.
    assert {p.name for p in profile.workspace_path.glob("*.md")} == set(files)
    for filename, text in files.items():
        assert (profile.workspace_path / filename).read_text(encoding="utf-8") == text
    spec = spec_from_profile(profile)
    monkeypatch.setattr(assets, "_skills_context", lambda _: "")
    monkeypatch.setattr(assets, "_publish_rules", lambda _: "")
    monkeypatch.setattr(assets, "memory_root", lambda _: "")
    users.ensure_user_profile(settings, profile.user_id).write_text("private profile", encoding="utf-8")
    context = assets.session_context(spec)
    if kind == "avatar":
        assert all(text in context for text in files.values())
        assert "private profile" not in context and "assistant" not in context
        assert not assets.user_profile_dir(spec)
        service.update_agent("sdk", engine=None)
        assert not (profile.workspace_path / "AGENT.md").exists()
    else:
        assert "assistant" in context and "private profile" in context
        assert files["RULE.md"].strip() in context


def test_tool_mode_setting_retires_only_idle_codex_runtimes(monkeypatch, tmp_path, codex_runtime):
    from agent import external
    from channel.web.api.agents import _engine_action

    bridge = Mock()
    bridge.iter_agent_instances.return_value = [
        ("writer", "sdk-chat", Mock()),
        ("writer", "api-chat", Mock(model=Mock(_codex_profile=None))),
    ]
    bridge._runtime_is_busy.return_value = False
    monkeypatch.setattr("bridge.bridge.Bridge", lambda: Mock(_agent_bridge=bridge))
    monkeypatch.setattr(config, "get_data_root", lambda: str(tmp_path))
    monkeypatch.setattr("channel.web.core._common.get_data_root", lambda: str(tmp_path))
    path = tmp_path / "config.json"
    path.write_text('{"model":"unchanged"}', encoding="utf-8")
    native = Mock(root="native-chat", busy=True)
    native.spec = parse_spec({"id": "writer", "preset": "codex"})
    monkeypatch.setattr(codex_runtime.pool, "sessions", lambda: [native])
    discard = Mock()
    monkeypatch.setattr(codex_runtime.pool, "discard", discard)

    def select(mode):
        return _engine_action("set_codex_tool_mode", {"mode": mode}, None)

    assert external.codex_tool_mode() == "native"
    with pytest.raises(ValueError):
        select("other")
    assert select("cowagent")["busy"]
    native.busy = False
    bridge._runtime_is_busy.return_value = True
    assert select("cowagent")["busy"]
    bridge.clear_session.assert_not_called()
    discard.assert_not_called()
    bridge._runtime_is_busy.return_value = False
    assert select("cowagent") == {"codex_tool_mode": "cowagent"}
    assert external.codex_tool_mode() == "cowagent"
    assert json.loads(path.read_text()) == {"model": "unchanged", "codex_tool_mode": "cowagent"}
    bridge.clear_session.assert_called_once_with("sdk-chat", "writer")
    discard.assert_called_once_with("writer", "native-chat", forget=False)
    assert select("native") == {"codex_tool_mode": "native"}


def test_tool_mode_check_uses_app_server_without_a_thread(usage_cli, codex_runtime):
    engine = {"preset": "codex"}
    native_key = probe._check_key(engine, "")
    config.config["codex_tool_mode"] = "cowagent"
    assert probe._check_key(engine, "") != native_key
    assert probe._check_key(engine, "") == probe._check_key(engine, "writer")
    cli = usage_cli.return_value
    cli.request.side_effect = [{}, {"account": {"type": "chatgpt"}}]
    assert check(engine)["status"] == probe.READY
    assert [call.args[0] for call in cli.request.call_args_list] == ["initialize", "account/read"]


@pytest.mark.parametrize("pinned", [True, False])
@pytest.mark.parametrize("permission", ["read-only", "workspace-write"])
def test_isolated_codex_uses_agent_tool_loop(tmp_path, monkeypatch, usage_cli, codex_runtime, pinned, permission):
    from agent import external
    from agent.protocol.agent import Agent
    from agent.protocol.agent_stream import AgentStreamExecutor
    from agent.tools.write.write import Write
    from agent.workspace import session_prefs
    from bridge.agent_bridge import AgentBridge, AgentLLMModel

    # Keep the test's catalog independent of MCP servers installed on this machine.
    monkeypatch.setattr("agent.tools.ToolManager", Mock())
    monkeypatch.setattr("agent.plugin.sync_tools_into_agent", Mock())
    config.config["codex_tool_mode"] = "cowagent"
    engine = {"preset": "codex"}
    profile = registry.AgentProfile("writer", "Writer", str(tmp_path), engine=None if pinned else engine)
    prefs = {"provider": "sdk", "model": "codex"} if pinned else {}
    session_prefs.set_prefs("chat", profile.id, permission=permission, **prefs)
    assert external.native_owner(profile, "chat") is None
    assert external.peer_for(profile) is None
    model = AgentLLMModel(None)
    tools = [Write()]
    agent = Agent("writer persona", model=model, tools=tools, workspace_dir=str(tmp_path), enable_skills=False)
    agent.agent_profile = profile
    agent.agent_id = profile.id
    AgentBridge.apply_session_prefs(None, agent, "chat", profile.id)
    assert model.model == "codex" and not model.drop_session_pin() and not model.fallback_available()
    output = tmp_path / "result.txt"
    injections = []
    names = []
    ids = {"threadId": "thread", "turnId": "turn"}

    def request(method, params, timeout):
        if method == "initialize":
            assert params["capabilities"]["experimentalApi"]
        elif method == "thread/start":
            assert params["ephemeral"] and params["isolatedDynamicTools"]
            assert params["environments"] == []
            (tool,) = params["dynamicTools"]
            names.append(tool["name"])
            return {"thread": {"id": "thread", "ephemeral": True}, "isolatedDynamicTools": True}
        elif method == "thread/inject_items":
            injections.append(params["items"])
        elif method == "turn/start":
            handlers = usage_cli.call_args.kwargs
            if len(names) == 1:
                handlers["on_request"](
                    "item/tool/call",
                    {
                        **ids,
                        "tool": names[0],
                        "arguments": {"path": str(output), "content": "done"},
                    },
                )
            else:
                notify = handlers["on_notification"]
                notify("item/agentMessage/delta", {**ids, "itemId": "msg", "delta": "answer"})
                notify("turn/completed", {**ids, "turn": {"id": "turn", "status": "completed"}})
            return {"turn": {"id": "turn"}}
        else:
            pytest.fail(method)

    usage_cli.return_value.request.side_effect = request
    events: list = []
    executor = AgentStreamExecutor(agent, model, agent.system_prompt, tools, max_turns=2, on_event=events.append)
    assert executor.run_stream("write") == "answer"
    assert len(names) == 2 and names[0] == names[1]
    assert "writer persona" in json.dumps(injections[0])
    call, result = injections[1][-2:]
    assert call["name"] == names[0] and result["call_id"] == call["call_id"]
    assert result["type"] == "function_call_output"
    (done,) = [event["data"] for event in events if event["type"] == "tool_execution_end"]
    assert done["tool_name"] == "write"
    if permission == "read-only":
        assert done["permission_denied"] and not output.exists()
        assert "read-only" in result["output"]
    else:
        assert done["status"] == "success" and output.read_text() == "done"
    session_prefs.set_prefs("chat", profile.id, provider="openai", model="api-model")
    AgentBridge.apply_session_prefs(None, agent, "chat", profile.id)
    assert model.model == "api-model" and model._codex_profile is None


@pytest.mark.parametrize("isolated, ephemeral", [(False, True), (True, False)])
def test_codex_refuses_unconfirmed_isolation(usage_cli, isolated, ephemeral):
    from agent.external.codex_model import CodexModel

    cli = usage_cli.return_value
    cli.request.side_effect = [{}, {"thread": {"ephemeral": ephemeral}, "isolatedDynamicTools": isolated}]
    model = CodexModel(registry.AgentProfile("writer", "Writer", "writer", engine={"preset": "codex"}))
    response = model.call_with_tools([{"role": "user", "content": "private"}], system="private")
    assert response["error"] and "isolated" in response["message"]
    assert [call.args[0] for call in cli.request.call_args_list] == ["initialize", "thread/start"]
    assert "private" not in str(cli.request.call_args_list)
    cli.close.assert_called_once()


def test_codex_cancel_while_waiting_for_first_delta(usage_cli):
    from agent.external.codex_model import CodexModel
    from agent.protocol.cancel import AgentCancelledError

    cancel = threading.Event()
    cli = usage_cli.return_value

    def request(method, params, timeout):
        if method == "thread/start":
            return {"thread": {"id": "thread", "ephemeral": True}, "isolatedDynamicTools": True}
        if method == "turn/start":
            cancel.set()
            return {"turn": {"id": "turn"}}

    cli.request.side_effect = request
    model = CodexModel(registry.AgentProfile("writer", "Writer", "writer", engine={"preset": "codex"}))
    with pytest.raises(AgentCancelledError):
        list(model.call_with_tools([{"role": "user", "content": "cancel"}], stream=True, cancel_event=cancel))
    cli.close.assert_called_once()


def test_codex_guest_keeps_its_tools_and_permission_ceiling(codex_runtime, tmp_path):
    from agent import external
    from agent.workspace import session_prefs
    from bridge.agent_bridge import AgentBridge, AgentLLMModel

    config.config["codex_tool_mode"] = "cowagent"
    engine = {"preset": "codex", "permission_mode": "read-only"}
    profile = registry.AgentProfile("guest", "Guest", str(tmp_path), engine=engine, tools=("read",))
    guest = Mock(model=AgentLLMModel(None), agent_profile=profile)
    session_prefs.set_prefs("chat", "host", provider="openai", model="host-model", permission="full-access")
    assert external.peer_for(profile) is None
    AgentBridge.apply_session_prefs(None, guest, "chat", "host", owns_conversation=False)
    assert guest.model._codex_profile is profile
    guest.apply_permission_mode.assert_called_once_with("read-only")


def test_isolated_codex_rejects_unknown_tool(usage_cli):
    from agent.external.codex_model import CodexModel

    def request(method, params, timeout):
        if method == "thread/start":
            assert not params["dynamicTools"]
            return {"thread": {"id": "thread", "ephemeral": True}, "isolatedDynamicTools": True}
        if method == "turn/start":
            usage_cli.call_args.kwargs["on_request"](
                "item/tool/call", {"threadId": "thread", "turnId": "turn", "tool": "bash", "arguments": {}}
            )
            return {"turn": {"id": "turn"}}

    usage_cli.return_value.request.side_effect = request
    model = CodexModel(registry.AgentProfile("writer", "Writer", "writer", engine={"preset": "codex"}))
    result = model.call_with_tools([{"role": "user", "content": "test"}], tools=[])
    assert result["error"] and "unavailable" in result["message"]
