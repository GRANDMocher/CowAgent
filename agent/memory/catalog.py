"""Durable project identities and lifecycle journal. Never rebuild these tables from Markdown."""

from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager

from agent import team, users
from agent.workspace import project_store as projects
from common.state_dir import project_memory_root

_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_projects(
 project_id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('project','default','private')),
 name TEXT NOT NULL, normalized_path TEXT NOT NULL, storage_key TEXT UNIQUE COLLATE NOCASE,
 owner_id TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active',
 created_at REAL NOT NULL, updated_at REAL NOT NULL, deleted_at REAL, dream_hash TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS one_default ON memory_projects(owner_id) WHERE kind='default';
CREATE UNIQUE INDEX IF NOT EXISTS private_path ON memory_projects(owner_id,normalized_path) WHERE kind='private';
CREATE TABLE IF NOT EXISTS memory_agents(
 agent_uid TEXT PRIMARY KEY, agent_id TEXT NOT NULL, name TEXT NOT NULL, storage_key TEXT UNIQUE COLLATE NOCASE,
 status TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL, deleted_at REAL);
CREATE UNIQUE INDEX IF NOT EXISTS current_agent ON memory_agents(agent_id) WHERE deleted_at IS NULL;
CREATE TABLE IF NOT EXISTS memory_participants(
 project_id TEXT REFERENCES memory_projects, agent_uid TEXT REFERENCES memory_agents,
 first_seen REAL NOT NULL, last_seen REAL NOT NULL, PRIMARY KEY(project_id,agent_uid));
CREATE TABLE IF NOT EXISTS memory_files(
 file_id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES memory_projects, agent_uid TEXT REFERENCES memory_agents,
 memory_type TEXT NOT NULL, memory_date TEXT, relative_path TEXT NOT NULL UNIQUE COLLATE NOCASE,
 content_hash TEXT, index_status TEXT NOT NULL DEFAULT 'pending', created_at REAL NOT NULL, updated_at REAL NOT NULL,
 CHECK((memory_type='long_term' AND agent_uid IS NULL AND memory_date IS NULL) OR
       (memory_type='detail' AND agent_uid IS NOT NULL AND memory_date IS NOT NULL)));
CREATE UNIQUE INDEX IF NOT EXISTS one_summary ON memory_files(project_id) WHERE memory_type='long_term';
CREATE UNIQUE INDEX IF NOT EXISTS one_detail ON memory_files(project_id,agent_uid,memory_date)
 WHERE memory_type='detail';
CREATE TABLE IF NOT EXISTS memory_archive_access(
 project_id TEXT REFERENCES memory_projects, user_id TEXT NOT NULL, role TEXT NOT NULL,
 archived_at REAL NOT NULL, revoked_at REAL, PRIMARY KEY(project_id,user_id));
CREATE TABLE IF NOT EXISTS memory_state(key TEXT PRIMARY KEY, value TEXT NOT NULL);

"""


# Entries belong to the file, not its derived chunks. Source IDs can also be
# historical migration fragments, so they survive removal of the source detail.
_ENTRIES = """
CREATE TABLE IF NOT EXISTS memory_entries(
 file_id TEXT NOT NULL REFERENCES memory_files(file_id) ON DELETE CASCADE,
 event_id TEXT NOT NULL, start_line INTEGER NOT NULL, end_line INTEGER NOT NULL,
 source_ids TEXT NOT NULL, before_hash TEXT, after_hash TEXT,
 PRIMARY KEY(file_id,event_id), CHECK(start_line>0 AND end_line>=start_line))
"""
_MARKER = re.compile(r"<!-- (event|sources):((?:[a-f0-9]{32}|[a-f0-9]{64})(?:,(?:[a-f0-9]{32}|[a-f0-9]{64}))*) -->")


def _extract_entries(text, detail):
    """v1 event markers follow headings, while source lists end a batch."""
    from agent.memory.service import digest

    lines, entries = [], []
    boundary = 0
    for line in text.splitlines(keepends=True):
        marker = _MARKER.fullmatch(line.strip())
        if not marker:
            lines.append(line)
            continue
        kind, ids = marker.groups()
        if detail and kind == "event" and len(ids) == 64 and lines and lines[-1].startswith("## "):
            entries.append((ids, len(lines), []))
        elif not detail and kind == "sources" and len(lines) > boundary:
            start = boundary
            while start < len(lines) and not lines[start].strip():
                start += 1
            if start == len(lines):
                raise ValueError("Missing memory source batch")
            entries.append((digest("".join(lines[start:])), start + 1, ids.split(",")))
            boundary = len(lines)
        else:
            raise ValueError("Unexpected memory marker")
    records = []
    for i, (event, start, sources) in enumerate(entries):
        end = entries[i + 1][1] - 1 if i + 1 < len(entries) else len(lines)
        while end > start and not lines[end - 1].strip():
            end -= 1
        records.append((event, start, end, json.dumps(sources)))
    return "".join(lines), records


def _upgrade_entries(db):
    """Commit all metadata before the first replacement. Interrupted upgrades
    resume from the remaining annotated files with the same stable keys."""
    from agent.memory.service import catalog_path, digest, _publish

    db.execute(_ENTRIES)
    pending = []
    for row in db.execute("SELECT * FROM memory_files").fetchall():
        path = catalog_path(db, row)
        if not path.exists() and not row["content_hash"]:
            continue
        text = path.read_text(encoding="utf8")
        clean, records = _extract_entries(text, row["memory_type"] == "detail")
        db.executemany(
            "INSERT OR IGNORE INTO memory_entries VALUES(?,?,?,?,?,NULL,NULL)",
            [(row["file_id"], *record) for record in records],
        )
        if records or digest(clean) != row["content_hash"]:
            pending.append((row["file_id"], path, digest(text), clean))
    if pending:
        db.commit()
        db.execute("BEGIN IMMEDIATE")
        if db.execute("PRAGMA user_version").fetchone()[0] == 2:
            return
        for fid, path, previous, clean in pending:
            current = digest(path.read_text(encoding="utf8"))
            if current != previous:
                raise RuntimeError("Memory changed during upgrade")
            if current != digest(clean):
                _publish(path, clean)
            db.execute(
                "UPDATE memory_files SET content_hash=?,index_status='pending' WHERE file_id=?", (digest(clean), fid)
            )
            # Never serve the old annotated snippets, even before the next sync.
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunks'").fetchone():
                db.execute("DELETE FROM chunks WHERE path=?", (fid,))
                db.execute("DELETE FROM files WHERE path=?", (fid,))
    db.execute("PRAGMA user_version=2")
    db.commit()
    db.execute("BEGIN IMMEDIATE")


def settle_entry(db, fid, actual):
    """A durable intent is completed only if the atomic replacement reached disk."""
    pending = db.execute(
        "SELECT before_hash,after_hash FROM memory_entries WHERE file_id=? AND after_hash IS NOT NULL", (fid,)
    ).fetchone()
    if not pending:
        return
    if actual == pending["after_hash"]:
        db.execute(
            "UPDATE memory_entries SET before_hash=NULL,after_hash=NULL WHERE file_id=? AND after_hash IS NOT NULL",
            (fid,),
        )
        db.execute(
            "UPDATE memory_files SET content_hash=?,index_status='pending',updated_at=? WHERE file_id=?",
            (actual, time.time(), fid),
        )
    elif actual == pending["before_hash"]:
        db.execute("DELETE FROM memory_entries WHERE file_id=? AND after_hash IS NOT NULL", (fid,))
    else:
        raise RuntimeError("Memory changed outside pending write")


@contextmanager
def transaction(root=None):
    """Short writer transactions also serialize append/replace across processes."""
    root = root or project_memory_root()
    if root.resolve() != root or (root / "memory.db").is_symlink():
        raise PermissionError("Unsafe memory location")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(root / "memory.db", timeout=15)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=ON")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if not version:
            db.executescript(_SCHEMA)
        elif version not in (1, 2):
            raise ValueError("Unsupported memory catalog version")
        db.execute("BEGIN IMMEDIATE")
        if db.execute("PRAGMA user_version").fetchone()[0] != 2:
            if root != project_memory_root() and db.execute("SELECT 1 FROM memory_files").fetchone():
                raise PermissionError("Unexpected memory root")
            _upgrade_entries(db)
        yield db
        db.commit()
    finally:
        db.close()


def _key(db, table, name, uid):
    # The suffix prevents Windows device names, including CON and LPT1.
    base = re.sub(r"[^\w-]+", "_", name.casefold())[:40].strip("_-") or "item"
    for n in range(6, 33, 2):
        candidate = f"{base}_{uid[:n]}"
        if not db.execute(f"SELECT 1 FROM {table} WHERE storage_key=?", (candidate,)).fetchone():
            return candidate
    raise ValueError("Duplicate memory identity")


def agent_record(db, profile):
    now = time.time()
    uid = profile.agent_uid
    status = "active" if profile.enabled else "disabled"
    row = db.execute("SELECT * FROM memory_agents WHERE agent_uid=?", (uid,)).fetchone()
    if not row:
        db.execute(
            "INSERT INTO memory_agents VALUES(?,?,?,?,?,?,?,NULL)",
            (uid, profile.id, profile.name, _key(db, "memory_agents", profile.name, uid), status, now, now),
        )
    elif row["status"] in ("deleted", "retiring") or row["agent_id"] != profile.id:
        raise PermissionError("Retired memory identity")
    elif (row["name"], row["status"]) != (profile.name, status):
        db.execute(
            "UPDATE memory_agents SET name=?, status=?, updated_at=? WHERE agent_uid=?",
            (profile.name, status, now, uid),
        )
    return uid


def project_record(db, kind, path, meta, name, user):
    owner = meta.get("creator_user_id") or user
    pid = meta.get("project_id")
    if kind != "project":
        found = db.execute(
            "SELECT project_id FROM memory_projects WHERE kind=? AND normalized_path=? AND owner_id=?",
            (kind, path, user),
        ).fetchone()
        pid = found[0] if found else uuid.uuid4().hex
    if not pid or not re.fullmatch("[a-f0-9]{32}", pid):
        raise PermissionError("Invalid project identity")
    now = time.time()
    row = db.execute("SELECT * FROM memory_projects WHERE project_id=?", (pid,)).fetchone()
    if row is None:
        db.execute(
            """INSERT INTO memory_projects
            (project_id,kind,name,normalized_path,storage_key,owner_id,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?)""",
            (pid, kind, name, path, _key(db, "memory_projects", name, pid), owner, now, now),
        )
    elif (row["kind"], row["normalized_path"], row["owner_id"], row["status"]) != (kind, path, owner, "active"):
        raise PermissionError("Project identity changed")
    elif row["name"] != name:
        db.execute("UPDATE memory_projects SET name=?,updated_at=? WHERE project_id=?", (name, now, pid))
    return pid


def _finish_project(db, pid, removed):
    now = time.time()
    db.execute(
        "UPDATE memory_projects SET status=?,deleted_at=?,updated_at=? WHERE project_id=? AND status='archiving'",
        ("archived" if removed else "active", now if removed else None, now, pid),
    )
    if not removed:
        db.execute("DELETE FROM memory_archive_access WHERE project_id=?", (pid,))


@contextmanager
def archiving_project(meta, path):
    """The pending row is committed before projects.json is replaced."""
    pid = meta.get("project_id")
    if not pid or not (project_memory_root() / "memory.db").is_file():
        yield
        return
    from config import base_conf

    with transaction() as db:
        changed = db.execute(
            """UPDATE memory_projects SET status='archiving',name=?,updated_at=?
            WHERE project_id=? AND normalized_path=? AND status='active'""",
            (projects._display_name({"meta": {path: meta}}, path), time.time(), pid, path),
        ).rowcount
        if changed:
            if not isinstance(meta.get("collaborator_ids", []), list):
                raise PermissionError("Invalid project membership")
            members = {u["id"] for u in users.list_users(base_conf(), for_update=True)}
            owner = meta.get("creator_user_id") or users.DEFAULT_USER_ID
            for uid in members.intersection({owner, *meta.get("collaborator_ids", [])}):
                db.execute(
                    "INSERT INTO memory_archive_access VALUES(?,?,?,?,NULL)",
                    (pid, uid, "owner" if uid == owner else "member", time.time()),
                )
    try:
        yield
    except Exception:
        if changed:
            with transaction() as db:
                _finish_project(db, pid, False)
        raise
    if changed:
        with transaction() as db:
            _finish_project(db, pid, True)


def revoke_archive_access(project_id, user_id):
    """Local administrative revocation. No implicit grants from participation."""
    with transaction() as db:
        db.execute(
            "UPDATE memory_archive_access SET revoked_at=? WHERE project_id=? AND user_id=?",
            (time.time(), project_id, user_id),
        )


@contextmanager
def retiring_agent(root, profile):
    directory = root / "agent_memory"
    with transaction(directory) as db:
        uid = agent_record(db, profile)
        db.execute("UPDATE memory_agents SET status='retiring' WHERE agent_uid=?", (uid,))
    try:
        yield
    except Exception:
        # A failed commit keeps the old registration. An interrupted process
        # leaves the pending row for startup reconciliation.
        with transaction(directory) as db:
            db.execute(
                "UPDATE memory_agents SET status=? WHERE agent_uid=? AND status='retiring'",
                ("active" if profile.enabled else "disabled", uid),
            )
        raise
    with transaction(directory) as db:
        db.execute(
            "UPDATE memory_agents SET status='deleted',deleted_at=?,updated_at=? WHERE agent_uid=?",
            (time.time(), time.time(), uid),
        )


def reconcile():
    """Resolve only journalled operations, never infer deletion from a missing file."""
    from config import base_conf
    from pathlib import Path
    from agent.registry import AgentRegistry

    if not (project_memory_root() / "memory.db").exists():
        return
    with projects._lock, transaction() as db:
        # Resolve both sides of replace(), including a failed first write.
        from agent.memory.service import catalog_path, digest

        for item in db.execute("SELECT * FROM memory_files").fetchall():
            path = catalog_path(db, item)
            if not path.exists() and not item["content_hash"]:
                settle_entry(db, item["file_id"], digest(""))
            elif path.is_file():
                actual = digest(path.read_text(encoding="utf8"))
                settle_entry(db, item["file_id"], actual)
                if actual != item["content_hash"]:
                    db.execute(
                        "UPDATE memory_files SET content_hash=?,index_status='pending' WHERE file_id=?",
                        (actual, item["file_id"]),
                    )
        if Path(projects._store_file()).is_file():
            data = projects._load(for_update=True)
            for row in db.execute("SELECT * FROM memory_projects WHERE status='archiving'").fetchall():
                meta = data["meta"].get(row["normalized_path"]) or {}
                _finish_project(db, row["project_id"], meta.get("project_id") != row["project_id"])
        path = team.team_file(base_conf())
        if path.is_file():
            roster = json.loads(path.read_text(encoding="utf-8-sig"))
            if not roster.get("agents"):
                return
            profiles = AgentRegistry.from_config({**base_conf(), **roster}).list()
            live = {p.agent_uid: p for p in profiles}
            for row in db.execute("SELECT * FROM memory_agents WHERE status='retiring'").fetchall():
                profile = live.get(row["agent_uid"])
                status = ("active" if profile.enabled else "disabled") if profile else "deleted"
                db.execute(
                    "UPDATE memory_agents SET status=?,deleted_at=?,updated_at=? WHERE agent_uid=?",
                    (status, None if profile else time.time(), time.time(), row["agent_uid"]),
                )
