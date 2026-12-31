"""Never run migration or restore against the developer's installation."""

import json
import sqlite3
from contextlib import closing

import pytest
import config
from agent import registry, users
from agent.memory import migrate_legacy as migration
from agent.memory.service import capture, MemoryService
from agent.workspace import project_store as projects
from cli.commands.backup import create_backup_archive, restore_backup_archive


def test_dry_run_quarantine_import_and_resume(tmp_path, monkeypatch):
    root = tmp_path / "instance"
    custom = tmp_path / "custom"
    settings = {"agent_workspace": str(root), "agents": [{"id": "host", "name": "Main", "workspace": str(custom)}]}
    monkeypatch.setattr(config, "config", settings)
    monkeypatch.setattr(registry, "_registry_pinned", False)
    owner = users.DEFAULT_USER_ID
    custom.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    projects.set_project_dir("work", str(project), "host", user_id=owner)
    pid = projects._load()["meta"][str(project)]["project_id"]
    daily = custom / "memory" / "users" / "person" / "2026-12-30.md"
    daily.parent.mkdir(parents=True)
    daily.write_text("Result: migration success\nTask: private chat\nOther project", encoding="utf8")
    legacy = custom / "MEMORY.md"
    legacy.write_text("Method: atomic writes\nPreference: red", encoding="utf8")
    db = custom / "memory" / "long-term" / "index.db"
    db.parent.mkdir()
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE sessions(id TEXT)")
        conn.execute("INSERT INTO sessions VALUES('preserved')")
        conn.commit()
    items = migration.preflight()
    assert len(items) == 2 and not (root / "agent_memory").exists()
    with pytest.raises(PermissionError):
        migration.check_cleanup(root, custom)
    with pytest.raises(PermissionError):
        capture(owner, "host", "work")
    reviews = [
        dict(
            **i,
            agent_id="host",
            agent_uid=registry.get_agent_registry().get().agent_uid,
            user_id=owner,
            project_id=pid,
            occurred_at="2026-12-30T09:30:00",
            start=1,
            end=2,
            shareable=True,
            evidence="verified task export",
        )
        for i in items
    ]
    with pytest.raises(ValueError):
        migration.migrate([reviews[0], dict(reviews[1], sha256="wrong")])
    with pytest.raises(PermissionError):
        capture(owner, "host", "work")
    for _ in range(2):
        report = migration.migrate(reviews)
        assert len(report["fragments"]) == 2
        assert "private chat" not in json.dumps(report)
    # An already imported fragment cannot be reassigned on a later run.
    other = tmp_path / "other"
    other.mkdir()
    projects.set_project_dir("other", str(other), "host", user_id=owner)
    other_id = projects._load()["meta"][str(other)]["project_id"]
    with pytest.raises(ValueError):
        migration.migrate([dict(reviews[0], project_id=other_id)])
    migration.migrate(reviews)
    assert not MemoryService(capture(owner, "host", "other")).files()
    migration.check_cleanup(root, custom)
    service = MemoryService(capture(owner, "host", "work"))
    assert service.highlights().count("atomic writes") == 1 and "red" not in service.highlights()
    detail = service.files(memory_type="detail")[0]
    body = service.get_content(detail["file_id"])["content"]
    assert body.count("migration success") == 1 and "private" not in body and "Other project" not in body
    assert not MemoryService(capture(owner, "host")).files()
    assert "Preference: red" in legacy.read_text(encoding="utf8")
    folder = root / "agent_memory" / "migration"
    snapshots = json.loads((folder / "snapshots.json").read_text(encoding="utf8"))
    for target in (db, folder / snapshots[str(db)]["backup"]):
        with closing(sqlite3.connect(target)) as conn:
            assert conn.execute("SELECT id FROM sessions").fetchone()[0] == "preserved"


@pytest.mark.parametrize("custom", [False, True])
def test_backup_restore(tmp_path, monkeypatch, custom):
    root = tmp_path / "source"
    root.mkdir()
    settings = {"agent_workspace": str(root)}
    if custom:
        (tmp_path / "external").mkdir()
        settings["agents"] = [{"id": "default", "name": "Demo", "workspace": str(tmp_path / "external")}]
    monkeypatch.setattr(config, "config", settings)
    monkeypatch.setattr(registry, "_registry_pinned", False)
    service = MemoryService(capture(users.DEFAULT_USER_ID, "default"))
    service.append("Result: backup test")
    file_id = service.files()[0]["file_id"]
    data = tmp_path / "data"
    data.mkdir()
    (data / "config.json").write_text(json.dumps(settings))
    archive = tmp_path / "backup.zip"
    create_backup_archive(archive, data, root)
    target = tmp_path / "restored"
    restore_backup_archive(archive, tmp_path / "restore-config", target)
    settings["agent_workspace"] = str(target)
    restored = MemoryService(capture(users.DEFAULT_USER_ID, "default"))
    assert "backup test" in restored.get_content(file_id)["content"]
