"""Offline migration. Dry run by default. Only explicitly reviewed fragments are importable."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

from agent import team, users
from agent.memory import catalog
from agent.registry import get_agent_registry
from agent.workspace import project_store
from common.atomic_write import write_json_atomic
from common.state_dir import instance_root, project_memory_root, shared_root
from config import base_conf


_config_file = None


def legacy_files(root):
    """Do not recurse through arbitrary project folders or symlinked user trees."""
    for pattern in (
        "MEMORY.md",
        "memory/*.md",
        "memory/users/*/*.md",
        "memory/users/*/memory/*.md",
        "users/*/MEMORY.md",
        "users/*/memory/*.md",
        "users/*/memory/users/*/*.md",
    ):
        for path in root.glob(pattern):
            if path.is_file():
                if path.resolve() != path or path.is_symlink():
                    raise PermissionError("Verify linked legacy files manually")
                yield path


def roots():
    return {
        instance_root(),
        shared_root().resolve(),
        *(p.workspace_path.resolve() for p in get_agent_registry().list()),
    }


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def preflight():
    settings = base_conf()
    if team.team_file(settings).exists():
        team.read_records(team.team_file(settings), "agents", for_update=True)
    users.list_users(settings, for_update=True)
    project_store._load(for_update=True)
    files = sorted({p for root in roots() for p in legacy_files(root)})
    return [{"source": str(p), "sha256": sha(p), "confidence": "unassigned"} for p in files]


class MigrationRequired(PermissionError):
    """A legacy installation is waiting for the offline cutover."""


def require_ready():
    """Fresh instances can start immediately. Legacy installs wait for verified cutover."""
    root = project_memory_root()
    if (root / "migration.lock").exists():
        raise MigrationRequired("Migration in progress")
    with catalog.transaction() as db:
        if not db.execute("SELECT 1 FROM memory_state WHERE key='ready'").fetchone():
            if any(next(legacy_files(r), None) for r in roots()):
                raise MigrationRequired("Run python -m agent.memory.migrate_legacy --apply offline")
            db.execute("INSERT INTO memory_state VALUES('ready','fresh')")


def check_cleanup(root, workspace):
    for path in legacy_files(workspace):
        key = sha(path)
        backup = root / "agent_memory" / "migration" / "unassigned" / key
        if (
            not backup.is_file()
            or sha(backup) != key
            or not (root / "agent_memory" / "migration" / "verified.json").is_file()
        ):
            raise PermissionError("Back up and migrate this Agent's legacy memory first")


def _snapshot(path, destination):
    """Use SQLite's consistent snapshot API, including committed WAL pages."""
    if destination.exists():
        with closing(sqlite3.connect(destination.as_uri() + "?mode=ro", uri=True)) as db:
            if db.execute("PRAGMA integrity_check").fetchone()[0] == "ok":
                return
        raise ValueError("Invalid migration backup")
    temp = destination.with_suffix(".tmp")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as src, closing(sqlite3.connect(temp)) as dst:
        src.backup(dst)
        if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Invalid database snapshot")
    temp.replace(destination)


def _backup(folder, items):
    restricted = folder / "unassigned"
    if restricted.resolve() != restricted:
        raise PermissionError("Unsafe backup directory")
    restricted.mkdir(mode=0o700, exist_ok=True)
    for item in items:
        target = restricted / item["sha256"]
        if target.is_symlink():
            raise PermissionError("Unsafe backup file")
        if not target.exists() or sha(target) != item["sha256"]:
            shutil.copyfile(item["source"], target)
        if sha(target) != item["sha256"]:
            raise ValueError("Source changed during migration")
    settings = base_conf()
    paths = [team.team_file(settings), users.users_file(settings), Path(project_store._store_file())]
    if _config_file:
        paths.append(_config_file)
    paths += [r / "memory" / "long-term" / "index.db" for r in sorted(roots())]
    paths.extend([shared_root() / "system" / "tasks.db", project_memory_root() / "memory.db"])
    manifest = {}
    for path in paths:
        if not path.is_file():
            continue
        dest = folder / (hashlib.sha256(str(path).encode()).hexdigest() + path.suffix)
        if path.suffix == ".db":
            _snapshot(path, dest)
        else:
            dest = folder / (sha(path) + ".json")
            shutil.copy2(path, dest)
            if sha(path) != sha(dest):
                raise ValueError("Registration changed")
        manifest[str(path)] = {"backup": dest.name, "sha256": sha(dest)}
    write_json_atomic(folder / "snapshots.json", manifest, private=True)


def _import(item, review):
    """A reviewer attests to history, owner, dates and shareability, bound to a source hash."""
    from agent.memory.service import MemoryContext, MemoryService, digest, facts
    from common.timezone import now_in_timezone
    from datetime import datetime

    if review.get("sha256") != item["sha256"] or not review.get("evidence") or review.get("shareable") is not True:
        raise ValueError("Missing historical evidence")
    profile = get_agent_registry().get(review["agent_id"])
    if profile.agent_uid != review["agent_uid"] or review["user_id"] != profile.user_id:
        raise PermissionError("Agent identity mismatch")
    data = project_store._load(for_update=True)
    path, meta = next((p, m) for p, m in data["meta"].items() if m.get("project_id") == review["project_id"])
    if not project_store._is_member(meta, profile.user_id):
        raise PermissionError("No project membership")
    stamp = datetime.fromisoformat(review["occurred_at"])
    if stamp.tzinfo:
        stamp = stamp.astimezone(now_in_timezone().tzinfo)
    # Only parse the verified snapshot, even if the original file changes during import.
    snapshot = project_memory_root() / "migration" / "unassigned" / item["sha256"]
    lines = snapshot.read_text(encoding="utf-8-sig").splitlines()
    start, end = review["start"], review["end"]
    if not 1 <= start <= end <= len(lines):
        raise ValueError("Invalid line range")
    event = digest(f"{item['sha256']}:{start}:{end}")
    long_term = Path(item["source"]).name.lower() == "memory.md"
    content = facts("\n".join(lines[start - 1 : end]), long_term)
    if not content:
        return event, "filtered"
    with catalog.transaction() as db:
        pid = catalog.project_record(
            db, "project", path, meta, project_store._display_name(data, path), profile.user_id
        )
        uid = catalog.agent_record(db, profile)
        # Reserve attribution before publishing. A retry may complete an interrupted
        # write but must never replay the same fragment into another project.
        key = "fragment:" + event
        attribution = json.dumps([pid, uid, stamp.isoformat(), long_term])
        db.execute("INSERT OR IGNORE INTO memory_state VALUES(?,?)", (key, attribution))
        if db.execute("SELECT value FROM memory_state WHERE key=?", (key,)).fetchone()[0] != attribution:
            raise ValueError("Conflicting fragment attribution")
        db.execute(
            "INSERT OR IGNORE INTO memory_participants VALUES(?,?,?,?)",
            (pid, uid, stamp.timestamp(), stamp.timestamp()),
        )
    service = MemoryService(MemoryContext(profile.user_id, pid, profile.id, uid, event, stamp, "migration"))
    if long_term:
        service.merge(content, digest(service.highlights()), [event], None)
    else:
        service.append(content)
    return event, "imported"


def migrate(reviews=()):
    """Run with writers stopped. The published report is the cutover receipt."""
    items = preflight()
    root = project_memory_root()
    folder = root / "migration"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.resolve() != folder:
        raise PermissionError("Invalid migration directory")
    folder.mkdir(mode=0o700, exist_ok=True)
    lock = root / "migration.lock"
    lock.touch()
    _backup(folder, items)
    by_name = {i["source"]: i for i in items}
    report = {"sources": items, "fragments": {}, "failed": 0}
    for item in items:
        item["outcome"] = "quarantined"
    for number, review in enumerate(reviews, 1):
        try:
            event, status = _import(by_name[review["source"]], review)
            report["fragments"][event] = {
                "status": status,
                "project_id": review["project_id"],
                "agent_uid": review["agent_uid"],
                "sha256": review["sha256"],
                "start": review["start"],
                "end": review["end"],
            }
            if status == "imported":
                by_name[review["source"]]["outcome"] = "reviewed_fragments"
        except Exception as exc:
            report["failed"] += 1
            report.setdefault("errors", []).append({"review": number, "reason": type(exc).__name__})
        write_json_atomic(folder / "progress.json", report, private=True)
    if report["failed"] or {i["source"]: i["sha256"] for i in preflight()} != {i["source"]: i["sha256"] for i in items}:
        raise ValueError("Migration incomplete. Check progress.json and retry offline.")
    from agent.memory.manager import MemoryManager

    manager = MemoryManager()
    try:
        manager.sync_files(force=True)
    finally:
        manager.close()
    with catalog.transaction() as db:
        if (
            db.execute("PRAGMA foreign_key_check").fetchone()
            or db.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
        ):
            raise ValueError("Catalog verification failed")
        if db.execute("SELECT 1 FROM memory_files WHERE index_status!='ready' AND content_hash IS NOT NULL").fetchone():
            raise ValueError("Index verification failed")
        write_json_atomic(folder / "verified.json", report, private=True)
        db.execute("INSERT OR REPLACE INTO memory_state VALUES('ready','migrated')")
    # Persist legacy project identities only after snapshotting the old registry.
    with project_store._lock:
        data = project_store._load(for_update=True)
        changed = False
        for entries in (list(data["meta"]), data["recents"], data["sessions"].values()):
            for entry in entries:
                path = project_store._entry_path(entry)
                if path and not (data["meta"].get(path) or {}).get("project_id"):
                    project_store._register_owner(data, path, users.DEFAULT_USER_ID)
                    changed = True
        if changed:
            project_store._save(data)
    lock.unlink()
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--review", type=Path)
    args = parser.parse_args()
    import config
    import os

    # Normal startup can repair configuration and create workspaces. Preflight
    # must never do either or log the raw config.
    global _config_file
    _config_file = Path(config.get_data_root()) / "config.json"
    source = _config_file if _config_file.is_file() else Path(config.get_config_template_path())
    settings = json.loads(source.read_text(encoding="utf-8-sig"))
    if os.environ.get("AGENT_WORKSPACE"):
        settings["agent_workspace"] = os.environ["AGENT_WORKSPACE"]
    config.config = config.Config(settings)
    reviews = json.loads(args.review.read_text(encoding="utf8")) if args.review else []
    if args.apply:
        result = migrate(reviews)
    else:
        items = preflight()
        result = {"count": len(items), "sources": items}
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
