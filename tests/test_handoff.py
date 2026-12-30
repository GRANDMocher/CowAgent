"""Run the real host loop and SQLite history with deterministic streaming models."""

import json
from types import SimpleNamespace

import pytest

from agent import registry
from agent.chat.service import ChatService
from agent.memory.conversation_store import ConversationStore
from agent.protocol.agent import Agent
from agent.routing import AgentRouter
from agent.tools.agent_delegate.agent_delegate import AgentDelegateTool
from agent.workspace import session_prefs
from bridge.agent_bridge import AgentBridge
from bridge.agent_initializer import AgentInitializer
from bridge.context import Context, ContextType
from config import config


@pytest.fixture
def room(tmp_path, monkeypatch):
    monkeypatch.setitem(config, "conversation_persistence", True)
    monkeypatch.setitem(config, "agent_delegation", {})
    monkeypatch.setitem(config, "agent_workspace", str(tmp_path))
    monkeypatch.setattr(session_prefs, "_store_file", lambda: str(tmp_path / "prefs.json"))
    session_prefs.set_prefs("s", "a", members=["b", "c"])
    store = ConversationStore(tmp_path / "history.db", agent_id="a")
    monkeypatch.setattr("agent.memory.get_conversation_store", lambda *a, **kw: store)
    profiles = [registry.AgentProfile(x, x.upper(), str(tmp_path / x), tools=("agent_delegate",)) for x in "abc"]
    roster = registry.AgentRegistry(profiles, "a")
    monkeypatch.setattr(registry, "get_agent_registry", lambda: roster)
    bridge = object.__new__(AgentBridge)
    bridge.agent_registry = roster
    bridge.agent_router = AgentRouter(roster)
    bridge.initializer = AgentInitializer(None, bridge)
    bridge._has_runtime = lambda *args: True
    bridge._schedule_mcp_hot_reload = lambda *_: None
    bridge.remember_context_usage = lambda *_: None
    bridge.get_agent = lambda session_id, agent_id, **kw: agents[agent_id]
    script, calls, events = [], [], []

    def model_for(speaker):
        def stream(request, **kwargs):
            calls.append((speaker, str(request.messages), str(request.tools)))
            action = script.pop(0)
            if isinstance(action, tuple):
                tools = [
                    {
                        "index": i,
                        "id": f"call-{len(calls)}-{i}",
                        "type": "function",
                        "function": {
                            "name": "agent_delegate",
                            "arguments": json.dumps({"agent_id": target, "task": f"task for {target}"}),
                        },
                    }
                    for i, target in enumerate(action)
                ]
                yield {"choices": [{"delta": {"tool_calls": tools}, "finish_reason": "tool_calls"}]}
            else:
                yield {"choices": [{"delta": {"content": action}, "finish_reason": "stop"}]}

        return SimpleNamespace(model="test", call_stream=stream)

    agents = {}
    for p in profiles:
        agents[p.id] = agent = Agent(
            "test",
            model=model_for(p.id),
            tools=[AgentDelegateTool()],
            workspace_dir=p.workspace,
            skip_context_files=True,
            enable_skills=False,
            output_mode="logger",
        )
        agent.agent_id = p.id
        agent.get_full_system_prompt = lambda **kw: "test"
    context = Context(ContextType.TEXT, "question", kwargs={"session_id": "s", "agent_id": "a", "channel_type": "web"})
    return SimpleNamespace(bridge=bridge, store=store, script=script, calls=calls, events=events, context=context)


@pytest.mark.parametrize("streaming", [False, True])
def test_chain_and_host_review(room, streaming):
    room.script.extend([("b",), ("c",), "guest answer", "host answer"])
    if streaming:
        ChatService(room.bridge).run("question", "s", room.events.append, agent_id="a")
    else:
        reply = room.bridge.agent_reply("question", room.context, room.events.append)
        assert reply.content == "host answer", (reply.content, room.calls)
        order = [e["type"] for e in room.events if e["type"] in ("tool_execution_end", "speaker_change", "agent_end")]
        assert order == ["tool_execution_end", "speaker_change"] * 2 + ["speaker_change", "agent_end"]
    assert [x[0] for x in room.calls] == list("abca")
    assert "task for c" in room.calls[2][1]
    assert "guest answer" in room.calls[-1][1]
    assert "判断任务完成情况" in room.calls[-1][1] or "Check the work" in room.calls[-1][1]
    assert "agent_delegate" in room.calls[-1][2]
    messages = room.store.load_history_page("s")["messages"]
    assert [m["content"] for m in messages if m["role"] == "user"] == ["question"]
    assert [m["extras"]["agent_id"] for m in messages[1:]] == list("abca")
    assert room.store.get_latest_pair_seqs("s")["user_seq"] == messages[0]["_seq"]
    room.store.delete_message_pair("s", messages[0]["_seq"])
    assert not room.store.load_history_page("s")["messages"]


@pytest.mark.parametrize("streaming", [False, True])
def test_host_reassigns_unfinished_work_after_automatic_review(room, streaming):
    room.script.extend([("b",), "verification pending", ("c",), "verification passed", "delivered"])
    if streaming:
        ChatService(room.bridge).run("question", "s", room.events.append, agent_id="a")
    else:
        reply = room.bridge.agent_reply("question", room.context, room.events.append)
        assert reply.content == "delivered"
        transfers = [e["data"]["result"] for e in room.events if e["type"] == "tool_execution_end"]
        assert [(t["agent_id"], t["depth"]) for t in transfers] == [("b", 1), ("c", 2)]
        assert sum(e["type"] == "agent_end" for e in room.events) == 1
    assert [x[0] for x in room.calls] == list("abaca")
    assert "verification pending" in room.calls[2][1]
    assert "agent_delegate" in room.calls[2][2]
    assert "verification passed" in room.calls[-1][1]
    assert "agent_delegate" in room.calls[-1][2]


def test_explicit_return(room):
    room.script.extend([("b",), ("a",), "done"])
    reply = room.bridge.agent_reply("question", room.context, room.events.append)
    assert reply.content == "done"
    assert [x[0] for x in room.calls] == list("aba")
    assert "task for a" in room.calls[-1][1]
    assert "收尾" not in room.calls[-1][1]


def test_direct_mention(room):
    room.context["speaker_agent_id"] = "c"
    room.script.extend(["guest answer", "done"])
    reply = room.bridge.agent_reply("question", room.context, room.events.append)
    assert reply.content == "done"
    assert [x[0] for x in room.calls] == list("ca")
    assert not any(e["type"] == "tool_execution_start" for e in room.events)


def test_web_card_finishes_before_next_speaker(room):
    from channel.web.core.channel import WebChannel

    web = object.__new__(WebChannel.__wrapped__)
    web.sse_streams = {"request": {}}
    web._publish_sse_event = lambda _, item: room.events.append(item)
    web._mark_stored_point = lambda *a, **kw: None
    room.context["on_event"] = web._make_sse_callback("request")
    room.script.extend([("b", "c"), "guest answer", "done"])
    room.bridge.agent_reply("question", room.context)
    assert [x[0] for x in room.calls] == list("aba")
    events = [e for e in room.events if e["type"] in ("tool_end", "speaker_change", "done", "stream_end")]
    assert [e["type"] for e in events] == ["tool_end", "speaker_change", "speaker_change"]
    assert events[0]["handoff"]["agent_id"] == events[1]["agent_id"] == "b"
    assert events[2]["agent_id"] == "a"
    stored = room.store.load_history_page("s")["messages"]
    assert "handed_off" in stored[1]["steps"][0]["result"]
    assert "Skipped" in stored[1]["steps"][1]["result"]


@pytest.mark.parametrize("streaming", [False, True])
def test_without_persistence(room, streaming, monkeypatch):
    room.script.extend([("b",), "guest answer", "done"])
    if streaming:
        ChatService(room.bridge).run(
            "question",
            "s",
            room.events.append,
            agent_id="a",
            persist=False,
            transcript=[{"role": "user", "content": "prior context"}],
        )
        assert "prior context" in room.calls[-1][1]
    else:
        monkeypatch.setitem(config, "conversation_persistence", False)
        room.bridge.agent_reply("question", room.context)
    assert [x[0] for x in room.calls] == list("aba")
    assert "question" in room.calls[1][1]
    assert "guest answer" in room.calls[2][1]
    assert not room.store.load_history_page("s")["messages"]


def test_cancel_stops_chain(room):
    from agent.protocol import get_cancel_registry

    def stop(event):
        if event["type"] == "tool_execution_end":
            get_cancel_registry().cancel_request("s")

    room.script.append(("b",))
    room.bridge.agent_reply("question", room.context, stop)
    assert [x[0] for x in room.calls] == ["a"]
    assert not get_cancel_registry().has_active("s")


def test_denial_does_not_end_run_or_block_host_review(room, monkeypatch):
    monkeypatch.setitem(config, "agent_delegation", {"allowed_targets": {"a": ["b"], "b": []}})
    room.script.extend([("c",), ("b",), ("a",), "guest answer", "done"])
    room.bridge.agent_reply("question", room.context, room.events.append)
    assert [x[0] for x in room.calls] == list("aabba")
    assert [e["data"]["status"] for e in room.events if e["type"] == "tool_execution_end"] == [
        "error",
        "success",
        "error",
    ]


def test_depth_limit_still_allows_host_return(room, monkeypatch):
    monkeypatch.setitem(config, "agent_delegation", {"max_depth": 1})
    room.script.extend([("b",), ("c",), ("a",), ("c",), "done"])
    room.bridge.agent_reply("question", room.context, room.events.append)
    assert [x[0] for x in room.calls] == list("abbaa")
    assert "task for a" in room.calls[-2][1]
    assert "Hand-off limit reached" in room.calls[-1][1]
    assert "agent_delegate" in room.calls[-1][2]


def test_automatic_review_preserves_hop_limit(room, monkeypatch):
    monkeypatch.setitem(config, "agent_delegation", {"max_depth": 1})
    room.script.extend([("b",), "partial result", ("c",), "host completed the rest"])
    reply = room.bridge.agent_reply("question", room.context, room.events.append)
    assert [x[0] for x in room.calls] == list("abaa")
    assert "agent_delegate" in room.calls[2][2]
    assert "Hand-off limit reached" in room.calls[3][1]
    assert reply.content == "host completed the rest"


def test_peer_can_pass_to_third_agent(room, monkeypatch):
    from agent.multiagent import InvokeResult, PeerAgent
    from agent.multiagent.inbound import serve_invoke

    def invoke(request, on_event):
        chunks = []
        serve_invoke(
            {
                "mode": request.mode,
                "source_agent_id": request.source_id,
                "target_agent_id": request.target_id,
                "root_session_id": request.root_session_id,
                "task": request.task,
                "depth": request.depth,
                "members": list(request.members),
                "history": list(request.history),
            },
            room.bridge,
            chunks.append,
        )
        result = chunks[-1]
        assert result["status"] == "done", result
        return InvokeResult(status="done", content=result["content"], handoff=result.get("handoff"))

    room.bridge._peer_speaker = lambda target, _: PeerAgent("b", "B") if target == "b" else None
    monkeypatch.setattr("agent.multiagent.get_transport", lambda: SimpleNamespace(invoke=invoke, register_peers=list))
    room.script.extend([("b",), ("c",), "third answer", "done"])
    reply = room.bridge.agent_reply("question", room.context, room.events.append)
    assert [x[0] for x in room.calls] == list("abca")
    assert "third answer" in room.calls[-1][1]
    assert reply.content == "done"


def test_guest_failure_returns_to_host(room):
    original = room.bridge.get_agent

    def get_agent(session_id, agent_id, **kwargs):
        if agent_id == "b":
            raise RuntimeError("private error details")
        return original(session_id, agent_id, **kwargs)

    room.bridge.get_agent = get_agent
    room.script.extend([("b",), "done"])
    reply = room.bridge.agent_reply("question", room.context, room.events.append)
    assert reply.content == "done"
    assert [x[0] for x in room.calls] == ["a", "a"]
    assert "private error details" not in room.calls[-1][1]
    assert "agent_delegate" in room.calls[-1][2]


def test_host_can_transfer_again_after_explicit_return(room):
    room.script.extend([("b",), ("a",), ("c",), "third answer", "done"])
    reply = room.bridge.agent_reply("question", room.context, room.events.append)
    assert [x[0] for x in room.calls] == list("abaca")
    assert "agent_delegate" in room.calls[2][2]
    assert "agent_delegate" in room.calls[-1][2]
    assert reply.content == "done"


def test_guest_timeout_does_not_cancel_host(monkeypatch):
    from agent.multiagent import handoff
    from agent.tools.agent_delegate.agent_delegate import DelegationPolicy

    now = [0]
    monkeypatch.setattr(handoff, "time", SimpleNamespace(monotonic=lambda: now[0]))
    turn = handoff.TeamTurn(owner="a", speaker="a")
    turn.register("guest-timeout", "s")
    try:
        assert turn.request("a", "b", "task", DelegationPolicy(timeout_seconds=1)) is None
        turn.advance()
        stop = turn.speaker_stop()
        now[0] = 2
        assert stop.is_set()
        assert turn.advance()
        assert turn.reviewing and turn.speaker == "a"
        assert not turn.speaker_stop().is_set()
        assert turn.advance() is None
    finally:
        turn.close()
