"""Project requests and chat creation through the console's real HTTP handlers."""

import json
from types import SimpleNamespace

import pytest

from agent import memory, registry, users
from agent.memory.conversation_store import ConversationStore
from agent.routing import AgentRouter
from agent.workspace import project_store, session_prefs
from bridge.bridge import Bridge
from channel.web.web_channel import build_app


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(project_store, "_store_file", lambda: str(tmp_path / "projects.json"))
    monkeypatch.setattr(project_store, "projects_root", lambda: str(tmp_path))
    monkeypatch.setattr(session_prefs, "members_index", lambda: {})
    monkeypatch.setattr(users, "user_exists", lambda settings, uid: uid in ("alice", "bob", "eve"))
    profiles = [
        registry.AgentProfile(uid, uid, str(tmp_path / uid), user_id=uid) for uid in ("alice", "bob", "eve")
    ]
    roster = registry.AgentRegistry(profiles, "alice")
    monkeypatch.setattr(registry, "get_agent_registry", lambda: roster)
    stores = {p.workspace: ConversationStore(tmp_path / f"{p.id}.db", agent_id=p.id) for p in profiles}
    monkeypatch.setattr(memory, "get_conversation_store", stores.__getitem__)
    monkeypatch.setattr(Bridge(), "get_agent_bridge", lambda: SimpleNamespace(agent_router=AgentRouter(roster)))
    app = build_app()

    def request(user, endpoint="projects/collaboration", method=None, **body):
        res = app.request(
            endpoint if endpoint.startswith("/") else "/api/" + endpoint,
            method=method or ("POST" if body else "GET"),
            headers={"X-Cow-User-Id": user, "Content-Type": "application/json"},
            data=json.dumps({"agent_id": user, **body}) if body else "",
        )
        data = json.loads(res.data)
        if data["status"] == "success":
            assert res.status.startswith("200")
        if data.get("code") == "agent_owner_only":
            assert res.status.startswith("403")
        return data

    yield request
    for store in stores.values():
        store.close_thread_connection()


def test_new_conversation_requires_own_agent(api):
    path = api("alice", "projects/create", name="Demo")["path"]
    foreign = {"agent_id": "bob", "session_id": "new"}
    assert api("alice", "sessions", **foreign)["code"] == "agent_owner_only"
    assert api("alice", "sessions", **foreign, project_dir=path)["code"] == "agent_owner_only"
    assert project_store.get_project_dir("new", "bob") is None
    assert api("alice", "/message", **foreign, message="hello")["code"] == "agent_owner_only"
    assert api("alice", "sessions/new/generate_title", agent_id="bob", user_message="hi")["code"] == "agent_owner_only"
    assert api("bob", "sessions", **foreign)["created"]
    # Existing shared history remains accessible, without creating a second row.
    assert not api("alice", "sessions", **foreign)["created"]


def test_invitation_is_private_and_requires_the_recipient(api):
    path = api("alice", "projects/create", name="Demo")["path"]
    assert api("bob", "projects/register", path=path)["status"] == "success"
    project = api("bob", "sessions?scope=all")["projects"][0]
    assert project["creator_user_id"] == "alice"
    assert api("bob", path=path, action="invite", target="eve")["status"] == "error"
    assert api("alice", path=path, action="invite", target="unknown")["status"] == "error"
    assert api("alice", path=path, action="invite", target="bob")["status"] == "success"
    assert api("bob", path=path, action="apply")["status"] == "error"
    assert api("eve")["requests"] == []
    assert "requests" not in api("eve", "projects?list=all")["projects"][0]
    invite = api("bob")["requests"][0]
    assert invite["recipient"] == "bob" and invite["sender"] == "alice"
    decision = dict(path=path, request_id=invite["id"], action="accept")
    for actor in ("alice", "eve"):
        assert api(actor, **decision)["status"] == "error"
    assert api("bob", "sessions", session_id="not-yet", project_dir=path)["code"] == "project_members_only"
    assert api("bob", **decision)["status"] == "success"
    assert api("bob", **decision)["status"] == "error"
    assert api("bob")["requests"] == []
    assert api("bob", "sessions", session_id="new", project_dir=path)["created"]
    sessions = api("alice", "sessions?scope=all")
    assert sessions["projects"][0]["collaborator_ids"] == ["bob"]
    assert sessions["total"] == 1 and sessions["sessions"][0]["project"]["path"] == path


def test_application_decline_retry_and_default_space(api, tmp_path):
    path = str(tmp_path.resolve())
    api("bob", "projects/register", path=path)
    assert api("bob", "sessions", session_id="owner", project_dir=path)["created"]
    assert api("eve", "sessions", session_id="free")["created"]
    assert api("eve", "projects/select", session="free", project_dir=path)["code"] == "project_members_only"
    assert api("eve", "projects/manage", method="DELETE", path=path)["status"] == "error"
    assert api("eve", path=path, action="apply", target="alice")["status"] == "success"
    assert api("alice")["requests"] == []
    first = api("bob")["requests"][0]
    assert api("bob", path=path, action="decline", request_id=first["id"])["status"] == "success"
    assert api("eve", "sessions", session_id="blocked", project_dir=path)["code"] == "project_members_only"
    assert api("eve", path=path, action="apply")["status"] == "success"
    second = api("bob")["requests"][0]
    assert api("bob", path=path, action="accept", request_id=first["id"])["status"] == "error"
    assert api("bob", path=path, action="accept", request_id=second["id"])["status"] == "success"
    assert api("eve", "sessions", session_id="allowed", project_dir=path)["created"]
    assert api("alice", "sessions", session_id="still-free")["created"]


def test_user_switch_after_selecting_an_empty_workspace(api, tmp_path):
    path = str(tmp_path.resolve())
    project_store.set_project_dir("draft", path, "bob", user_id="alice")
    project_store.set_project_dir("draft", path, "alice", user_id="alice")
    assert api("bob", "sessions", session_id="draft")["code"] == "project_members_only"
    assert api("alice", "sessions", session_id="draft")["created"]
    assert api("bob", "sessions?scope=all")["sessions"][0]["session_id"] == "draft"
    assert api("alice", path=path, action="invite", target="bob")["status"] == "success"
    assert api("alice", "projects/manage", method="PUT", path=path, name="Renamed")["status"] == "success"
    assert api("bob")["requests"][0]["name"] == "Renamed"
