"""Synthetic multi-Agent instance. Exercise actual HTTP handlers, tools and SQLite."""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from types import SimpleNamespace

import pytest
import config
from agent import registry, users
from agent.admin import AgentAdminService
from agent.memory import MemoryManager, catalog
from agent.memory.service import MemoryService, capture, current_memory, controlled_path
from agent.tools.memory import MemoryGetTool, MemoryRecordTool, MemorySearchTool
from agent.workspace import project_store as projects
from channel.web.web_channel import build_app

USER = users.DEFAULT_USER_ID


@pytest.fixture
def instance(tmp_path, monkeypatch):
    settings = {
        "agent_workspace": str(tmp_path),
        "knowledge": False,
        "agents": [
            {"id": "host", "name": "Owner"},
            {"id": "writer", "name": "Writer"},
            {"id": "other", "name": "Other", "user_id": "bob"},
        ],
        "default_agent_id": "host",
    }
    monkeypatch.setattr(config, "config", settings)
    monkeypatch.setattr(registry, "_registry_pinned", False)
    (tmp_path / "agents" / "writer").mkdir(parents=True)
    users.users_file(settings).write_text(json.dumps({"users": [{"id": "bob", "name": "Bob"}]}))
    admin = AgentAdminService(str(tmp_path / "config.json"), settings)
    monkeypatch.setattr("channel.web.api.agents._agent_admin_service", lambda: admin)
    monkeypatch.setattr("channel.web.api.agents._reload_agent_runtime", lambda *args, **kwargs: None)
    monkeypatch.setattr("agent.admin._forget_agent_conversations", lambda *args: None)
    app = build_app()

    def request(url, method="GET", actor=USER, **body):
        res = app.request(
            "/api/" + url,
            method=method,
            headers={"Content-Type": "application/json", "X-Cow-User-Id": actor},
            data=json.dumps(body) if body else "",
        )
        return json.loads(res.data)

    token = current_memory.set(None)
    try:
        yield request
    finally:
        current_memory.reset(token)


def test_web_handoff_archive_and_recreate(instance, tmp_path):
    api = instance
    path = api("projects/create", "POST", name="Demo")["path"]
    manager = MemoryManager()
    try:
        for agent in ("host", "writer"):
            res = api("projects/select", "POST", agent_id=agent, session="work", project_dir=path)
            assert res["status"] == "success", res
            ctx = capture(USER, agent, "work")
            current_memory.set(ctx)
            MemoryRecordTool(manager).execute({"fact": f"Verification: smoke passed by {agent}"})
            assert "smoke" in MemorySearchTool(manager).execute({"query": "smoke"}).result
        page = api("memory?agent_id=host")
        assert page["projects"][0]["counts"] == {"long_term": 0, "detail": 2}
        files = page["files"]
        assert len(files) == 2 and all(len(f["participants"]) == 2 for f in files)
        writer = next(f for f in files if f["agent"]["agent_id"] == "writer")
        query = "project_id=" + ctx.project_id + "&file_id=" + writer["file_id"]
        assert api("memory/content?agent_id=other&" + query, actor="bob")["status"] == "error"
        assert api("memory/content?agent_id=writer&" + query, actor="bob")["status"] == "error"
        assert api("agents", "POST", action="delete", id="writer")["status"] == "success"
        current_memory.set(capture(USER, "host", "work"))
        assert "smoke" in MemoryGetTool(manager).execute({"file_id": writer["file_id"]}).result
        assert "deleted" in MemorySearchTool(manager).execute({"query": "smoke"}).result
        assert api("projects/manage", "DELETE", path=path, agent_id="host")["status"] == "success"
        assert not projects.list_projects()
        assert api("memory/content?agent_id=host&" + query)["status"] == "error"
        assert "smoke" in api("memory/content?include_archived=1&agent_id=host&" + query)["content"]
        assert (
            api("memory/delete?agent_id=host", "POST", file_id=writer["file_id"], project_id=ctx.project_id)["status"]
            == "error"
        )
        with pytest.raises(PermissionError):
            MemoryService().append("Result: too late")
        projects.set_project_dir("work", path, "host", user_id=USER)
        assert capture(USER, "host", "work").project_id != ctx.project_id
        catalog.revoke_archive_access(ctx.project_id, USER)
        assert api("memory/content?include_archived=1&agent_id=host&" + query)["status"] == "error"
        assert not (tmp_path / "MEMORY.md").exists() and not list((tmp_path / "memory").glob("*.md"))
    finally:
        manager.close()


def test_concurrency_dates_and_isolation(instance, tmp_path):
    ctx = capture(USER, "host", occurred_at=datetime(2026, 12, 30, 23, 59))
    service = MemoryService(ctx)
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(lambda i: service.append(f"Result: build {i}", event_id=str(i)), list(range(10)) * 2))
    assert sum(results) == 10
    assert not service.append("用户偏好：绿色\nResult: password=abc\nTask: contact a@example.org")
    assert service.append("验证：全部通过", occurred_at=datetime(2026, 12, 31, 0, 1))
    assert [f["memory_date"] for f in service.files()] == ["2026-12-31", "2026-12-30"]
    assert len(list((tmp_path / "agent_memory" / "details").glob("*/*/*.md"))) == 2
    assert not MemoryService(capture("bob", "other")).files(all_projects=True)
    assert not projects.list_projects()
    for invalid in ("", None, "missing", "bob"):
        with pytest.raises(PermissionError):
            capture(invalid, "host")
    for path in ("../x.md", "/tmp/test.md", "details/a/b/../x.md", "C:/file.md"):
        with pytest.raises(PermissionError):
            controlled_path(path)


def test_switch_dream_and_rebuild(instance, tmp_path):
    manager = MemoryManager()
    try:
        for name in ("Alpha", "Beta"):
            path = tmp_path / name
            path.mkdir()
            projects.set_project_dir("s", str(path), "host", user_id=USER)
            ctx = capture(USER, "host", "s")
            current_memory.set(ctx)
            service = MemoryService(ctx)
            assert service.append("Result: completed " + name)
            manager.flush_manager.llm_model = SimpleNamespace(
                call=lambda request: {
                    "choices": [
                        {
                            "message": {
                                "content": "Method: smoke testing\nDecision: retain staging\nMethod: user likes red"
                            }
                        }
                    ]
                }
            )
            assert manager.flush_manager.deep_dream()
            assert not manager.flush_manager.deep_dream()
            assert "red" not in service.highlights()
            if name == "Alpha":
                old = ctx
        assert len(list((tmp_path / "agent_memory" / "long_term").glob("*.md"))) == 2
        assert MemoryService(old).append("Result: asynchronous completion", event_id="late")
        manager.sync_files(force=True)
        assert not asyncio.run(manager.search("asynchronous"))
        assert not asyncio.run(manager.search("staging", cross_project=True))
        hits = asyncio.run(manager.search("smoke", cross_project=True))
        assert len(hits) == 2 and all("staging" not in h.snippet for h in hits)
        assert asyncio.run(manager.search("asynchronous", project_id=old.project_id, memory_type="detail"))
        path.rename(tmp_path / "offline")
        assert capture(USER, "host", "s").project_id == ctx.project_id
        with pytest.raises(PermissionError):
            service.append("Result: disconnected")
        with projects.task_project_scope("s", str(tmp_path)):
            private = capture(USER, "host", "s")
            assert private.project_id != ctx.project_id
            assert MemoryService(private).append("Task: temporary directory")
    finally:
        manager.close()


def test_recovery_after_file_publication(instance, tmp_path, monkeypatch):
    from agent.memory import service

    ctx = capture(USER, "host", event_id="same-task")
    memory = MemoryService(ctx)
    real = service._publish

    def interrupted(path, body):
        real(path, body)
        raise OSError("simulated interruption")

    with monkeypatch.context() as patch:
        patch.setattr(service, "_publish", interrupted)
        with pytest.raises(OSError):
            memory.append("Result: finished")
    catalog.reconcile()
    assert len(memory.files()) == 1
    assert not memory.append("Result: finished")
    fid = memory.files()[0]["file_id"]
    assert memory.get_content(fid)["content"].count("finished") == 1
    assert (
        instance("memory/delete?agent_id=host", "POST", file_id=fid, project_id=ctx.project_id)["status"] == "success"
    )
    assert memory.files() == []


def test_async_attribution_and_archived_members(instance, tmp_path):
    from threading import Event

    project = tmp_path / "primary"
    project.mkdir()
    path = str(project)
    projects.set_project_dir("work", path, "host", user_id=USER)
    projects.collaborate(path, USER, "invite", "bob")
    old = capture(USER, "host", "work")
    current_memory.set(old)
    ready = Event()
    manager = MemoryManager()
    try:

        def summarize(request):
            assert ready.wait(10)
            return {"content": "Result: delayed completion"}

        manager.flush_manager.llm_model = SimpleNamespace(call=summarize)
        assert manager.flush_memory([{"role": "assistant", "content": "finished"}])
        projects.set_project_dir("work", None, "host")
        new = capture(USER, "host", "work")
        current_memory.set(new)
        ready.set()
        manager.flush_manager._last_flush_thread.join(10)
        assert not MemoryService(new).files()
        assert len(MemoryService(old).files()) == 1
        other = MemoryService(capture("bob", "other"))
        assert not other.files(all_projects=True)
        invitation = projects.ProjectSnapshot().requests_for("bob")[0]
        projects.collaborate(path, "bob", "accept", request_id=invitation["id"])
        assert len(other.files(all_projects=True)) == 1
        projects.delete_project(path, user_id=USER)
        assert not other.files(all_projects=True)
        assert len(other.files(all_projects=True, include_archived=True)) == 1
        catalog.revoke_archive_access(old.project_id, "bob")
        assert not other.files(all_projects=True, include_archived=True)
    finally:
        ready.set()
        manager.close()


def test_guard_paths_and_commands(instance, tmp_path):
    from agent.permission.policy import check_tool_call
    from agent.tools.utils.credentials import is_credential_path
    from agent.tools.utils.memory_guard import requires_memory_sandbox
    from agent.workspace.service import WorkspaceService
    from channel.web.core._common import _is_path_allowed
    from agent.tools.bash.bash import Bash
    from agent.assets.manifest import is_asset_path

    path = tmp_path / "agent_memory" / "memory.db"
    capture(USER, "host")
    assert requires_memory_sandbox()
    assert is_credential_path(str(path)) and not _is_path_allowed(str(path))
    assert not is_asset_path("agent_memory/memory.db")
    assert not check_tool_call("full-access", "read", {"path": str(path)}).allowed
    assert not check_tool_call("full-access", "bash", {"command": "cat agent_memory/memory.db"}).allowed
    assert not check_tool_call("read-only", "memory_record", {"fact": "Task: sample"}).allowed
    assert "isolated shell" in Bash({"cwd": str(tmp_path)}).execute({"command": "echo synthetic"}).result
    with pytest.raises(ValueError):
        WorkspaceService(str(tmp_path)).resolve("agent_memory/memory.db")
    with pytest.raises(ValueError):
        WorkspaceService(str(tmp_path)).resolve("memory/2026-12-31.md")


def test_pending_members_and_reused_agent_id(instance, tmp_path):
    path = str(tmp_path / "project")
    (tmp_path / "project").mkdir()
    projects.set_project_dir("session", path, "writer", user_id=USER)
    old = capture(USER, "writer", "session")
    MemoryService(old).append("Result: initial")
    projects.collaborate(path, USER, "invite", "bob")
    admin = AgentAdminService(str(tmp_path / "config.json"), config.base_conf())
    admin.archive_agent("writer")
    other = MemoryService(capture(USER, "host"))
    assert other.files(all_projects=True)[0]["agent"]["status"] == "disabled"
    admin.delete_agent("writer")
    admin.create_agent("writer", "Writer")
    assert capture(USER, "writer").agent_uid != old.agent_uid
    assert other.files(all_projects=True)[0]["agent"]["status"] == "deleted"
    projects.delete_project(path, user_id=USER)
    assert not MemoryService(capture("bob", "other")).files(all_projects=True, include_archived=True)


def test_hybrid_retrieval_and_path_substitution(instance, tmp_path):
    # Identical vectors guarantee a hit if either SQL scope is accidentally omitted.
    vectors = SimpleNamespace(embed_query=lambda _: [1.0, 0.0], embed_batch=lambda rows: [[1.0, 0.0] for _ in rows])
    manager = MemoryManager(embedding_provider=vectors)
    try:
        own = capture(USER, "host")
        current_memory.set(own)
        service = MemoryService(own)
        assert service.append("Result: visible")
        assert MemoryService(capture("bob", "other")).append("Result: unrelated")
        manager.sync_files(force=True)
        results = asyncio.run(manager.search("unrelated"))
        assert len(results) == 1 and "visible" in results[0].snippet
        fid = service.files()[0]["file_id"]
        with catalog.transaction() as db:
            # Even a syntactically valid path must match the catalog's immutable keys.
            db.execute("UPDATE memory_files SET relative_path=? WHERE file_id=?", ("details/x/y/2026-12-30.md", fid))
        with pytest.raises(PermissionError):
            service.get_content(fid)
    finally:
        manager.close()


def test_migration_notice(instance, tmp_path):
    (tmp_path / "MEMORY.md").write_text("old synthetic file", encoding="utf8")
    assert instance("memory?agent_id=host")["code"] == "migration_required"


def test_vector_failure_keeps_fresh_keywords_and_retries(instance):
    def unavailable(_):
        raise TimeoutError("synthetic outage")

    current_memory.set(capture(USER, "host"))
    memory = MemoryService()
    manager = MemoryManager()
    try:
        memory.append("Result: first")
        manager.sync_files(force=True)
        provider = SimpleNamespace(embed_query=unavailable, embed_batch=unavailable)
        manager.embedding_provider = provider
        memory.append("Result: second", event_id="next")
        assert asyncio.run(manager.search("second"))
        assert manager.visible_stats()["embedded"] == 0
        provider.embed_batch = lambda rows: [[1.0, 0.0] for _ in rows]
        provider.embed_query = lambda _: [1.0, 0.0]
        assert asyncio.run(manager.search("unrelated"))
        assert manager.visible_stats()["embedded"] > 0
    finally:
        manager.close()


def test_missing_roster_blocks_fallback(instance):
    service = MemoryService(capture(USER, "host"))
    assert service.append("Result: sample")
    # Losing the identity file must not change the effective caller.
    users.users_file(config.base_conf()).rename(users.users_file(config.base_conf()).with_suffix(".offline"))
    with pytest.raises(PermissionError):
        service.files()
    with pytest.raises(PermissionError):
        capture(USER, "host")


def test_v1_markers_upgrade_recovery_and_web(instance, tmp_path, monkeypatch):
    """Simulate a v1 catalog and a crash just after removing the first marker."""
    from agent.memory import service
    from agent.memory.service import digest

    ctx = capture(USER, "host", event_id="first")
    current_memory.set(ctx)
    memory = MemoryService(ctx)
    assert memory.append("Task: first")
    detail = memory.files()[0]["file_id"]
    assert memory.merge("Method: smoke", digest(""), [detail], None)
    summary = memory.files(memory_type="long_term")[0]["file_id"]
    manager = MemoryManager()
    try:
        manager.sync_files(force=True)
        # Recreate actual v1 layout, including a second task and a multi-source batch.
        fragment = digest("legacy")
        old = {
            detail: f"\n## 10:00:00 · Task: first\n<!-- event:{ctx.event_id} -->\nResult: passed\n"
            f"\n## 11:00:00 · Task: next\n<!-- event:{digest('next')} -->\n\n",
            summary: f"\nMethod: smoke\n<!-- sources:{detail},{fragment} -->\n"
            f"\nLesson: measure\n<!-- sources:{detail} -->\n",
        }
        paths = {}
        with catalog.transaction() as db:
            for row in db.execute("SELECT * FROM memory_files").fetchall():
                fid = row["file_id"]
                paths[fid] = service.catalog_path(db, row)
                service._publish(paths[fid], old[fid])
                db.execute("UPDATE memory_files SET content_hash=? WHERE file_id=?", (digest(old[fid]), fid))
            db.execute("DROP TABLE memory_entries")
            db.execute("PRAGMA user_version=1")
        publish = service._publish

        def interrupted(path, body):
            publish(path, body)
            raise OSError("simulated interruption")

        with monkeypatch.context() as patch:
            patch.setattr(service, "_publish", interrupted)
            with pytest.raises(OSError):
                catalog.reconcile()
        catalog.reconcile()
        catalog.reconcile()
        assert not memory.append("Task: first")
        assert not memory.append("Task: next", event_id="next")
        for fid, path in paths.items():
            response = instance(f"memory/content?agent_id=host&project_id={ctx.project_id}&file_id={fid}")
            assert response["content"] == path.read_text(encoding="utf8")
            assert "<!--" not in response["content"]
        assert memory.highlights() == "\nMethod: smoke\n\nLesson: measure\n"
        assert memory.append("Result: later", event_id="later")
        assert memory.merge("Decision: retain", digest(memory.highlights()), [detail], None)
        manager.sync_files(force=True)
        with catalog.transaction() as db:
            assert db.execute("PRAGMA user_version").fetchone()[0] == 2
            rows = db.execute("SELECT * FROM memory_entries WHERE file_id=? ORDER BY start_line", (summary,)).fetchall()
            assert [(x["start_line"], x["end_line"], json.loads(x["source_ids"])) for x in rows] == [
                (2, 2, [detail, fragment]),
                (4, 4, [detail]),
                (6, 6, [detail]),
            ]
            assert db.execute("SELECT count(*) FROM memory_entries WHERE file_id=?", (detail,)).fetchone()[0] == 3
            assert not db.execute("SELECT 1 FROM chunks WHERE text LIKE '%<!--%'").fetchone()
        assert all("<!--" not in p.read_text(encoding="utf8") for p in paths.values())
        memory.delete_daily(detail)
        with catalog.transaction() as db:
            assert not db.execute("SELECT 1 FROM memory_entries WHERE file_id=?", (detail,)).fetchone()
            assert db.execute("SELECT count(*) FROM memory_entries WHERE file_id=?", (summary,)).fetchone()[0] == 3
    finally:
        manager.close()


def test_retry_before_publication(instance, monkeypatch):
    from agent.memory import service

    memory = MemoryService(capture(USER, "host", event_id="retry"))

    def fail(path, body):
        raise OSError("no space")

    with monkeypatch.context() as patch:
        patch.setattr(service, "_publish", fail)
        with pytest.raises(OSError):
            memory.append("Task: retry")
    assert not memory.files()
    assert memory.append("Task: retry")
    assert not memory.append("Task: retry")
    assert memory.get_content(memory.files()[0]["file_id"])["content"].count("Task: retry") == 1


def test_new_agents_share_knowledge_without_private_memory_dirs(instance, tmp_path, monkeypatch):
    from agent.assets.manifest import is_asset_path, iter_assets
    from agent.knowledge.service import KnowledgeService
    from agent.memory import MemoryConfig, clear_conversation_store_cache, get_conversation_store
    from agent.tools.utils.memory_guard import protected_memory
    from common.state_dir import KNOWLEDGE_INDEX_FILES

    # Exercise creation and first use: opening a search used to recreate memory/ here.
    settings = config.base_conf()
    monkeypatch.setitem(settings, "knowledge", True)
    admin = AgentAdminService(str(tmp_path / "config.json"), settings)
    admin.create_agent("fresh", "Fresh")
    admin.create_agent("copy", "Copy", clone_from="fresh")
    kb = tmp_path / "knowledge"
    (kb / "topic.md").write_text("sharedneedle", encoding="utf8")
    try:
        for agent in ("fresh", "copy"):
            workspace = tmp_path / "agents" / agent
            assert workspace.is_dir() and not (workspace / "memory").exists()
            assert not (workspace / "MEMORY.md").exists()
            current_memory.set(capture(USER, agent))
            assert MemoryService().append("Result: shared test")
            store = get_conversation_store(str(workspace))
            assert store._db_path == tmp_path / "memory" / "long-term" / "index.db"
            manager = MemoryManager(MemoryConfig(workspace_root=str(workspace)))
            try:
                hits = asyncio.run(manager.search("sharedneedle"))
                assert [hit.path for hit in hits] == ["knowledge/topic.md"]
                assert manager._knowledge.storage.db_path == kb / "index.db"
                assert not asyncio.run(manager.search("sharedneedle", knowledge=False))
                assert not (workspace / "memory").exists()
                assert not any(rel.startswith("knowledge/index.db") for rel, _ in iter_assets(tmp_path))
            finally:
                manager.close()
        # Index and journal files may not be synced, downloaded or renamed as categories.
        service = KnowledgeService(str(workspace))
        for name in KNOWLEDGE_INDEX_FILES:
            assert not is_asset_path("knowledge/" + name)
            assert protected_memory(kb / name)
        with pytest.raises(ValueError):
            service.rename_category("index.db", "moved")
        assert (kb / "index.db").is_file() and is_asset_path("knowledge/topic.md")
    finally:
        clear_conversation_store_cache()
