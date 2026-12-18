"""Delegation outcomes are written back to the conversation they belong to.

A delegated run works in its own private session; when the delegating turn is
cut off (cancelled, timed out, abandoned) the main transcript kept no trace of
what the teammate did. ``agent_delegate`` now records a small pair — a hidden
``[DELEGATION]`` marker turn plus the outcome — in the user-facing
conversation, flushed once the turn's own messages are stored.
"""

import json
import threading
from types import SimpleNamespace

import pytest

from agent.memory.conversation_store import ConversationStore
from agent.registry import AgentProfile, AgentRegistry
from agent.tools.agent_delegate import (
    agent_delegate as delegate_module,
)
from agent.tools.agent_delegate.agent_delegate import (
    AgentDelegateTool,
    _conversation_root,
    attach_agent_delegate_to_tool,
    flush_delegation_records,
    remember_delegation_record,
)
from bridge.agent_bridge import AgentBridge
from bridge.context import Context, ContextType
from bridge.reply import Reply, ReplyType


def _registry():
    return AgentRegistry(
        [
            AgentProfile("primary", "Primary", "/tmp/record-primary"),
            AgentProfile("research", "Research", "/tmp/record-research"),
            AgentProfile("designer", "Designer", "/tmp/record-designer"),
        ],
        "primary",
    )


@pytest.fixture(autouse=True)
def _clean_pending_records():
    delegate_module.clear_pending_delegation_records()
    yield
    delegate_module.clear_pending_delegation_records()


@pytest.fixture(autouse=True)
def _team_members(monkeypatch):
    from agent.workspace import session_prefs

    members = {"members": ["research"]}
    monkeypatch.setattr(session_prefs, "get_prefs", lambda sid, aid: dict(members))
    return members


def _store(tmp_path):
    store = ConversationStore(tmp_path / "conversations.db")
    store.append_messages(
        "user-session",
        [{"role": "user", "content": [{"type": "text", "text": "do the thing"}]}],
        channel_type="web",
    )
    return store


def _context(agent_id="primary", session_id="user-session", **values):
    context = Context(ContextType.TEXT, "source turn", kwargs={})
    context["agent_id"] = agent_id
    context["session_id"] = session_id
    for key, value in values.items():
        context[key] = value
    return context


class FakeBridge:
    def __init__(self, store=None, registry=None, reply=None):
        self.agent_registry = registry or _registry()
        self.store = store
        self.reply = reply or Reply(ReplyType.TEXT, "delegated result")
        self.cached = None

    @staticmethod
    def _cancel_key(agent_id, token, default_agent_id):
        return token if agent_id == default_agent_id else f"{agent_id}::{token}"

    def agent_reply(self, query, context=None, on_event=None):
        return self.reply

    def get_conversation_store(self, agent_id=None):
        return self.store

    def get_cached_agent(self, session_id=None, agent_id=None):
        return self.cached


def _tool(bridge, context=None, **config):
    tool = AgentDelegateTool(config or None)
    attach_agent_delegate_to_tool(
        tool, bridge, context or _context()
    )
    return tool


def _record_rows(store, session_id="user-session"):
    return store.load_messages(session_id, max_turns=100, with_authors=True)


# ------------------------------------------------------------ root resolution


def test_origin_carries_the_root_conversation_down_the_chain():
    context = _context(
        agent_id="research",
        session_id="delegate_primary_research_x",
        delegation_root_session="user-session",
        delegated_project_origin=("user-session", "primary"),
    )
    assert _conversation_root(dict(context.kwargs), SimpleNamespace(id="research")) == (
        "user-session",
        "primary",
    )


def test_without_origin_the_current_turn_is_the_root():
    context = _context(agent_id="primary", session_id="user-session")
    assert _conversation_root(dict(context.kwargs), SimpleNamespace(id="primary")) == (
        "user-session",
        "primary",
    )


# ------------------------------------------------------------ recording tool


def test_successful_delegation_is_stored_in_the_conversation(tmp_path):
    store = _store(tmp_path)
    bridge = FakeBridge(store=store)
    tool = _tool(bridge)

    result = tool.execute({"agent_id": "research", "task": "Check the evidence"})
    assert result.status == "success"

    # Nothing is written until the run that owns the conversation flushes.
    assert len(_record_rows(store)) == 1
    assert flush_delegation_records(bridge, "user-session", "primary") == 1
    assert flush_delegation_records(bridge, "user-session", "primary") == 0

    rows = _record_rows(store)
    assert len(rows) == 3
    marker, outcome = rows[1], rows[2]
    assert marker["role"] == "user"
    marker_text = marker["content"][0]["text"]
    assert marker_text.startswith("[DELEGATION]")
    assert "Primary(primary) → Research(research)" in marker_text
    assert "done" in marker_text
    assert "Check the evidence" in marker_text

    assert outcome["role"] == "assistant"
    assert outcome["agent_id"] == "research"
    text = outcome["content"][0]["text"]
    assert text.startswith("### Primary → Research")
    assert "Task: Check the evidence" in text
    assert "delegated result" in text


def test_failed_delegation_records_the_failure_under_the_delegator(tmp_path):
    store = _store(tmp_path)
    bridge = FakeBridge(store=store, reply=Reply(ReplyType.ERROR, "target exploded"))
    tool = _tool(bridge)

    result = tool.execute({"agent_id": "research", "task": "Do work"})
    assert result.status == "error"
    assert flush_delegation_records(bridge, "user-session", "primary") == 1

    marker, outcome = _record_rows(store)[1:]
    assert "failed" in marker["content"][0]["text"]
    assert outcome["agent_id"] == "primary"
    assert "target exploded" in outcome["content"][0]["text"]
    assert "failed" in outcome["content"][0]["text"]


def test_timed_out_delegation_is_recorded_too(tmp_path, monkeypatch):
    store = _store(tmp_path)
    bridge = FakeBridge(store=store)

    from contextlib import contextmanager

    @contextmanager
    def expired_deadline(*args, **kwargs):
        flag = threading.Event()
        flag.set()
        yield flag

    monkeypatch.setattr(delegate_module, "_local_run_deadline", expired_deadline)
    tool = _tool(bridge, timeout_seconds=1)

    result = tool.execute({"agent_id": "research", "task": "Slow work"})
    assert result.status == "error"
    assert flush_delegation_records(bridge, "user-session", "primary") == 1

    marker, outcome = _record_rows(store)[1:]
    assert "failed" in marker["content"][0]["text"]
    assert outcome["agent_id"] == "primary"
    assert "time budget" in outcome["content"][0]["text"]


def test_nested_delegation_records_into_the_root_conversation(tmp_path, _team_members):
    _team_members["members"] = ["research", "designer"]
    store = _store(tmp_path)
    bridge = FakeBridge(store=store)
    nested = _context(
        agent_id="research",
        session_id="delegate_primary_research_x",
        delegation_root_session="user-session",
        delegated_project_origin=("user-session", "primary"),
    )
    tool = _tool(bridge, context=nested)

    result = tool.execute({"agent_id": "designer", "task": "Polish the banner"})
    assert result.status == "success"

    # The delegated session itself is not the record's home; the root is.
    assert flush_delegation_records(bridge, "delegate_primary_research_x", "research") == 0
    assert flush_delegation_records(bridge, "user-session", "primary") == 1

    rows = _record_rows(store)
    assert len(rows) == 3
    assert rows[2]["agent_id"] == "designer"
    assert "Research(research) → Designer(designer)" in rows[1]["content"][0]["text"]


def test_long_content_is_clipped_and_has_a_task_preview(tmp_path):
    store = _store(tmp_path)
    bridge = FakeBridge(
        store=store, reply=Reply(ReplyType.TEXT, "x" * (delegate_module._DELEGATION_RECORD_MAX_CHARS + 50))
    )
    tool = _tool(bridge)
    long_task = "第一行任务\n" + "y" * 500
    tool.execute({"agent_id": "research", "task": long_task})

    assert flush_delegation_records(bridge, "user-session", "primary") == 1
    marker, outcome = _record_rows(store)[1:]
    marker_text = marker["content"][0]["text"]
    assert "第一行任务" in marker_text and "y" * 50 not in marker_text
    body = outcome["content"][0]["text"]
    assert body.endswith("…")
    assert len(body) < delegate_module._DELEGATION_RECORD_MAX_CHARS + 500


def test_flush_is_a_no_op_when_the_session_was_deleted_mid_run(tmp_path):
    store = ConversationStore(tmp_path / "conversations.db")
    bridge = FakeBridge(store=store)
    tool = _tool(bridge)
    tool.execute({"agent_id": "research", "task": "Check"})

    # No session row was ever stored: a record alone must not create one.
    assert flush_delegation_records(bridge, "user-session", "primary") == 0
    assert store.load_messages("user-session", max_turns=10) == []


def test_flush_never_raises_when_storage_is_broken():
    class BrokenBridge(FakeBridge):
        def get_conversation_store(self, agent_id=None):
            raise RuntimeError("disk gone")

    bridge = BrokenBridge()
    remember_delegation_record(
        {"session_id": "s", "agent_id": "primary"},
        SimpleNamespace(id="primary", name="Primary"),
        SimpleNamespace(id="research", name="Research"),
        "task",
        content="done",
    )
    assert flush_delegation_records(bridge, "s", "primary") == 0


# ------------------------------------------------------- shared history / UI


def test_flush_mirrors_the_record_into_a_cached_runtime(tmp_path):
    store = _store(tmp_path)
    bridge = FakeBridge(store=store)
    cached = SimpleNamespace(
        messages=[], messages_lock=threading.Lock()
    )
    bridge.cached = cached
    _tool(bridge).execute({"agent_id": "research", "task": "Check the evidence"})

    assert flush_delegation_records(bridge, "user-session", "primary") == 1
    assert len(cached.messages) == 2
    assert cached.messages[1]["role"] == "assistant"
    assert "delegated result" in cached.messages[1]["content"][0]["text"]


def test_shared_history_shows_the_record_to_other_members_and_the_target(tmp_path, monkeypatch):
    store = _store(tmp_path)
    bridge = FakeBridge(store=store)
    bridge.cached = None
    _tool(bridge).execute({"agent_id": "research", "task": "Check the evidence"})
    assert flush_delegation_records(bridge, "user-session", "primary") == 1

    monkeypatch.setattr("agent.registry.get_agent_registry", _registry)
    from bridge.agent_initializer import AgentInitializer

    saved = store.load_messages("user-session", max_turns=100, with_authors=True)

    host_history = AgentInitializer._shared_history(saved, "primary")
    host_texts = [m["content"][0]["text"] for m in host_history]
    assert any(t.startswith("Research(@research)：") and "delegated result" in t for t in host_texts)

    target_history = AgentInitializer._shared_history(saved, "research")
    assert any(
        m["role"] == "assistant" and "delegated result" in m["content"][0]["text"]
        for m in target_history
    )


def test_history_ui_hides_the_marker_and_labels_the_outcome_with_its_author(tmp_path):
    store = _store(tmp_path)
    bridge = FakeBridge(store=store)
    _tool(bridge).execute({"agent_id": "research", "task": "Check the evidence"})
    assert flush_delegation_records(bridge, "user-session", "primary") == 1

    page = store.load_history_page("user-session")
    turns = page["messages"]
    assert [turn["role"] for turn in turns] == ["user", "assistant"]
    assert turns[0]["content"] == "do the thing"
    assert "delegated result" in turns[1]["content"]
    assert turns[1]["extras"]["agent_id"] == "research"
    dumped = json.dumps(turns, ensure_ascii=False)
    assert "[DELEGATION]" not in dumped

    # The nav timeline is built from user messages: the hidden marker is not one.
    nav = store.list_user_messages("user-session")
    assert [item["preview"] for item in nav["messages"]] == ["do the thing"]


def test_regenerating_a_turn_keeps_the_record_that_followed_it(tmp_path):
    store = _store(tmp_path)
    bridge = FakeBridge(store=store)
    _tool(bridge).execute({"agent_id": "research", "task": "Check the evidence"})
    assert flush_delegation_records(bridge, "user-session", "primary") == 1

    # Regenerate/retry deletes the user turn and its reply, but the marker
    # starts the next turn, so the record stays in the transcript.
    deleted = store.delete_message_pair("user-session", 0, delete_user=True)
    assert deleted == 1
    remaining = _record_rows(store)
    assert len(remaining) == 2
    assert "delegated result" in remaining[1]["content"][0]["text"]


# --------------------------------------------------------------- run hooks


def test_agent_reply_flushes_records_after_its_own_messages(tmp_path, monkeypatch):
    from agent.protocol.agent_stream import AgentStreamExecutor

    store = ConversationStore(tmp_path / "conversations.db")
    registry = _registry()
    bridge = object.__new__(AgentBridge)
    bridge.agent_registry = registry
    bridge._agent_instances = {}
    bridge._agents_lock = threading.RLock()
    bridge.get_conversation_store = lambda agent_id=None: store
    bridge.route_context = lambda context: "primary"
    bridge._seed_team_members = lambda *args, **kwargs: None
    bridge._schedule_mcp_hot_reload = lambda agent: None
    monkeypatch.setattr("agent.evolution.trigger.note_user_turn", lambda *a, **k: None)
    monkeypatch.setattr("agent.evolution.trigger.mark_run_active", lambda *a, **k: None)

    class _Agent:
        def __init__(self):
            self.messages = []
            self.messages_lock = threading.RLock()
            self.tools = []
            self.model = SimpleNamespace()
            self.workspace_dir = str(tmp_path / "p")

        def run_stream(self, user_message, on_event=None, on_executor=None, **_):
            # The delegation finishes inside the turn; the record must land
            # after the turn's own messages, not in between.
            remember_delegation_record(
                {"session_id": "s1", "agent_id": "primary"},
                SimpleNamespace(id="primary", name="Primary"),
                SimpleNamespace(id="research", name="Research"),
                "Check the evidence",
                status="done",
                content="delegated result",
            )
            self._last_run_new_messages = [
                {"role": "user", "content": [{"type": "text", "text": user_message}]},
                {"role": "assistant", "content": [{"type": "text", "text": "all done"}]},
            ]
            self.messages = list(self._last_run_new_messages)
            return "all done"

    agent = _Agent()
    bridge.get_agent = lambda **kwargs: agent
    context = Context(
        ContextType.TEXT, "new q",
        {"session_id": "s1", "channel_type": "web", "agent_id": "primary"},
    )
    reply = bridge.agent_reply("new q", context=context)
    assert reply.type == ReplyType.TEXT

    rows = store.load_messages("s1", max_turns=100, with_authors=True)
    labels = [
        row["content"][0]["text"] if isinstance(row["content"][0], dict) else row["content"]
        for row in rows
    ]
    assert labels[0] == "new q"
    assert labels[1] == "all done"
    assert labels[2].startswith("[DELEGATION]")
    assert "delegated result" in labels[3]


def test_chat_service_flushes_records_after_its_turn(tmp_path, monkeypatch):
    from agent.chat.service import ChatService
    from agent.protocol.agent_stream import AgentStreamExecutor

    store = ConversationStore(tmp_path / "conversations.db")
    stored_batches = []
    agent = SimpleNamespace(
        model=SimpleNamespace(), tools=[], max_steps=5,
        messages=[], messages_lock=threading.Lock(), workspace_dir=None,
        get_full_system_prompt=lambda: "system",
        _execute_post_process_tools=lambda: None,
    )

    class _Bridge:
        agent_registry = SimpleNamespace(default_agent_id="primary")

        @staticmethod
        def _resolve_agent_id(agent_id=None):
            return agent_id or "primary"

        @staticmethod
        def _cancel_key(agent_id, token, default_agent_id):
            return token

        @staticmethod
        def get_agent(session_id=None, agent_id=None):
            return agent

        @staticmethod
        def get_conversation_store(agent_id=None):
            return store

        @staticmethod
        def get_cached_agent(session_id=None, agent_id=None):
            return agent

    class _Registry:
        def register(self, *args, **kwargs):
            return threading.Event()

        def unregister(self, *args, **kwargs):
            pass

    class _Executor:
        run_start_index = AgentStreamExecutor.run_start_index

        def __init__(self, *, messages, on_event, **_):
            self.messages = messages
            self.on_event = on_event
            self.run_user_message = None

        def run_stream(self, query):
            remember_delegation_record(
                {"session_id": "s1", "agent_id": "primary"},
                SimpleNamespace(id="primary", name="Primary"),
                SimpleNamespace(id="research", name="Research"),
                "Check the evidence",
                status="done",
                content="delegated result",
            )
            self.run_user_message = {"role": "user", "content": [{"type": "text", "text": query}]}
            self.messages.extend([
                self.run_user_message,
                {"role": "assistant", "content": [{"type": "text", "text": "all done"}]},
            ])
            return "all done"

    def persist(sid, messages, channel_type="", workspace_root=None):
        stored_batches.append([m["content"][0]["text"] for m in messages])
        store.append_messages(sid, messages, channel_type=channel_type)
        return True

    monkeypatch.setattr("agent.protocol.get_cancel_registry", lambda: _Registry())
    monkeypatch.setattr("agent.protocol.get_steer_registry", lambda: _Registry())
    monkeypatch.setattr(ChatService, "_persist_messages", staticmethod(persist))
    monkeypatch.setattr("agent.protocol.agent_stream.AgentStreamExecutor", _Executor)

    service = ChatService(_Bridge())
    service._build_context = lambda *args, **kwargs: Context(
        ContextType.TEXT, "q", {"session_id": "s1", "agent_id": "primary"}
    )
    service._mark_run_active = lambda *args, **kwargs: None
    service._note_evolution_turn = lambda *args, **kwargs: None
    service.run("new q", "s1", lambda chunk: None)

    assert stored_batches == [["new q", "all done"]]
    rows = store.load_messages("s1", max_turns=100, with_authors=True)
    labels = [row["content"][0]["text"] for row in rows]
    assert labels[:2] == ["new q", "all done"]
    assert labels[2].startswith("[DELEGATION]")
    assert "delegated result" in labels[3]
