"""The single authority for task-scoped project memory, including tool and Web reads."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime

from agent import team, users
from agent.memory import catalog
from agent.registry import get_agent_registry
from agent.workspace import project_store as projects
from common.log import logger
from common.state_dir import project_memory_root
from common.timezone import now_in_timezone
from config import base_conf


@dataclass(frozen=True)
class MemoryContext:
    user_id: str
    project_id: str
    agent_id: str
    agent_uid: str
    event_id: str
    occurred_at: datetime
    source: str


current_memory: ContextVar[MemoryContext | None] = ContextVar("project_memory", default=None)


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def caller(user_id, agent_id):
    """An absent user is unambiguous only on a single-user installation."""
    settings = base_conf()
    ids = {u["id"] for u in users.list_users(settings, for_update=True)}
    if (
        user_id is None
        and ids == {users.DEFAULT_USER_ID}
        and all(p.user_id == users.DEFAULT_USER_ID for p in get_agent_registry().list())
    ):
        user_id = users.DEFAULT_USER_ID
    if user_id not in ids:
        raise PermissionError("Unknown memory user")
    profile = get_agent_registry().get(agent_id)
    if profile.user_id != user_id:
        raise PermissionError("Agent unavailable")
    # The registry's general availability fallback cannot authorize a read.
    if team.team_file(settings).exists():
        records = team.read_records(team.team_file(settings), "agents", for_update=True)
        if not any(
            r.get("id") == profile.id
            and r.get("enabled", True)
            and r.get("agent_uid", profile.agent_uid) == profile.agent_uid
            and r.get("user_id", users.DEFAULT_USER_ID) == user_id
            for r in records
        ):
            raise PermissionError("Agent registration unavailable")
    return profile


def _check_registries(db):
    """After an installation has a roster, its disappearance is not a single-user reset."""
    settings = base_conf()
    for name, path in (("team", team.team_file(settings)), ("users", users.users_file(settings))):
        key = "roster:" + name
        if path.is_file():
            db.execute("INSERT OR IGNORE INTO memory_state VALUES(?,'present')", (key,))
        elif db.execute("SELECT 1 FROM memory_state WHERE key=?", (key,)).fetchone():
            raise PermissionError("Missing identity registry")


def capture(user_id, agent_id, session_id="", *, owner_agent_id=None, event_id=None, occurred_at=None, source="task"):
    """Resolve before work begins. Background workers must reuse this immutable value."""
    from agent.memory.migrate_legacy import require_ready

    profile = caller(user_id, agent_id)
    user = profile.user_id
    require_ready()
    with projects._lock:
        kind, path, meta, name = projects.memory_binding(session_id, owner_agent_id or profile.id)
        if not path and session_id and not os.path.isfile(projects._store_file()):
            with catalog.transaction() as db:
                if db.execute("SELECT 1 FROM memory_projects WHERE kind='project' AND status='active'").fetchone():
                    raise PermissionError("Project registry missing")
        if kind == "project" and not projects._is_member(meta, user):
            raise PermissionError("Project unavailable")
        with catalog.transaction() as db:
            _check_registries(db)
            uid = catalog.agent_record(db, profile)
            pid = catalog.project_record(db, kind, path, meta, name, user)
            now = time.time()
            if source not in ("browser", "dream"):
                db.execute(
                    """INSERT INTO memory_participants VALUES(?,?,?,?)
                ON CONFLICT(project_id,agent_uid) DO UPDATE SET last_seen=excluded.last_seen""",
                    (pid, uid, now, now),
                )
    return MemoryContext(
        user, pid, profile.id, uid, digest(str(event_id or uuid.uuid4())), occurred_at or now_in_timezone(), source
    )


def inherit_task(parent, agent_id, event_id):
    """Delegation can change the speaker, never the already captured project."""
    from dataclasses import replace

    try:
        profile = caller(parent.user_id, agent_id)
        with MemoryService(parent).authorized() as (db, visible):
            if parent.project_id not in visible:
                raise PermissionError("Parent project unavailable")
            uid = catalog.agent_record(db, profile)
            now = time.time()
            db.execute(
                """INSERT INTO memory_participants VALUES(?,?,?,?)
                       ON CONFLICT(project_id,agent_uid) DO UPDATE SET last_seen=excluded.last_seen""",
                (parent.project_id, uid, now, now),
            )
        value = replace(
            parent,
            agent_id=agent_id,
            agent_uid=uid,
            event_id=digest(str(event_id or uuid.uuid4())),
            occurred_at=now_in_timezone(),
            source="delegation",
        )
    except Exception as exc:
        logger.warning("[Memory] Delegation unavailable (%s)", type(exc).__name__)
        value = None
    return current_memory.set(value)


def begin_task(*args, **kwargs):
    """A missing or invalid binding disables memory without breaking the chat."""
    try:
        value = capture(*args, **kwargs)
    except Exception as exc:
        logger.warning("[Memory] Task memory unavailable (%s)", type(exc).__name__)
        value = None
    return current_memory.set(value)


def controlled_path(relative):
    """Accept only the exact catalog layout. Reject aliases, links and junctions."""
    if not re.fullmatch(r"(?:long_term/[\w-]+|details/[\w-]+/[\w-]+/\d{4}-\d\d-\d\d)\.md", relative):
        raise PermissionError("Invalid memory path")
    path = project_memory_root() / relative
    if path.resolve() != path or path.is_symlink() or (path.exists() and path.stat().st_nlink != 1):
        raise PermissionError("Unsafe memory path")
    return path


def catalog_path(db, row):
    """A valid-looking path cannot substitute another project's or author's file."""
    project = db.execute("SELECT storage_key FROM memory_projects WHERE project_id=?", (row["project_id"],)).fetchone()
    if row["memory_type"] == "detail":
        author = db.execute("SELECT storage_key FROM memory_agents WHERE agent_uid=?", (row["agent_uid"],)).fetchone()
        expected = f"details/{project[0]}/{author[0]}/{row['memory_date']}.md"
    else:
        expected = f"long_term/{project[0]}.md"
    if row["relative_path"] != expected:
        raise PermissionError("Memory ownership mismatch")
    return controlled_path(expected)


def _publish(path, body):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    staged = path.with_name("." + uuid.uuid4().hex + ".tmp")
    try:
        with staged.open("x", encoding="utf-8", newline="") as out:
            out.write(body)
            out.flush()
            os.fsync(out.fileno())
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)


# Only labelled task facts may survive an LLM response or an explicit write.
_PRIVATE = re.compile(
    r"偏好|喜好|喜欢|习惯|称呼|个人|私聊|隐私|用户|姓名|住址|密码|密钥|口令|凭据|令牌|手机号|邮箱|身份证|"
    r"prefer|likes?\b|favorite|private|personal|user\b|password|passwd|secret|token|api[ _-]?key|credential|"
    r"bearer|cookie|sk-[\w-]+|https?://|@|\d{7,}|(?:[A-Z]:\\|/home/|/Users/)|<!--|[<>]|[A-Za-z0-9_-]{32,}",
    re.I,
)
_POINT = r"决策|里程碑|方法|教训|Decision|Milestone|Method|Lesson"
_DETAIL = r"任务|操作|失败|结果|验证|交接|待办|Task|Action|Failure|Result|Verification|Handoff|TODO"


def shareable_lines(text):
    """Exclude recognizable sensitive lines both before and after summarization."""
    return (line for line in text.splitlines() if not _PRIVATE.search(line))


def facts(text, long_term=False, methods_only=False):
    allowed = "方法|教训|Method|Lesson" if methods_only else _POINT
    if not long_term:
        allowed += "|" + _DETAIL
    lines = []
    for raw in shareable_lines(text):
        line = raw.strip(" \t*-•")
        if len(line) > 500 or not re.fullmatch(rf"({allowed})[:：]\s*\S.+", line, re.I):
            continue
        if line not in lines:
            lines.append(line)
    return "\n".join(lines)


class MemoryService:
    def __init__(self, context=None):
        self.ctx = context or current_memory.get()
        if not isinstance(self.ctx, MemoryContext):
            raise PermissionError("No authorized memory context")

    @contextmanager
    def authorized(self, include_archived=False):
        """Re-read membership on every operation. No content cache survives a switch."""
        ctx = self.ctx
        if ctx.source != "migration" and (project_memory_root() / "migration.lock").exists():
            raise PermissionError("Memory migration in progress")
        with projects._lock, catalog.transaction() as db:
            _check_registries(db)
            profile = caller(ctx.user_id, ctx.agent_id)
            if profile.agent_uid != ctx.agent_uid or catalog.agent_record(db, profile) != ctx.agent_uid:
                raise PermissionError("Agent changed")
            data = projects._load(for_update=True)
            visible = {}
            for row in db.execute("SELECT * FROM memory_projects"):
                pid = row["project_id"]
                path = row["normalized_path"]
                name = row["name"]
                status = row["status"]
                if status == "archived":
                    if (
                        not include_archived
                        or not db.execute(
                            """SELECT 1 FROM memory_archive_access
                        WHERE project_id=? AND user_id=? AND revoked_at IS NULL""",
                            (pid, ctx.user_id),
                        ).fetchone()
                    ):
                        continue
                elif status != "active":
                    continue
                elif row["kind"] == "project":
                    meta = data["meta"].get(path) or {}
                    if meta.get("project_id") != pid or not projects._is_member(meta, ctx.user_id):
                        continue
                    name = projects._display_name(data, path)
                elif row["owner_id"] != ctx.user_id:
                    continue
                if path and status == "active" and not os.path.isdir(path):
                    status = "unavailable"
                visible[pid] = dict(project_id=pid, project_name=name, kind=row["kind"], status=status)
            yield db, visible

    def files(
        self,
        *,
        project_id=None,
        all_projects=False,
        include_archived=False,
        agent_uid=None,
        date_from=None,
        date_to=None,
        memory_type=None,
    ):
        with self.authorized(include_archived) as (db, visible):
            if not all_projects:
                target = project_id or self.ctx.project_id
                visible = {target: visible[target]} if target in visible else {}
            if not visible:
                return []
            agents = {}
            live = {p.agent_uid: p for p in get_agent_registry().list()}
            for row in db.execute("SELECT * FROM memory_agents"):
                uid = row["agent_uid"]
                p = live.get(uid) if row["status"] not in ("deleted", "retiring") else None
                agents[uid] = dict(
                    agent_uid=uid,
                    agent_id=row["agent_id"],
                    name=p.name if p else row["name"],
                    status=("active" if p.enabled else "disabled") if p else row["status"],
                )
            result = []
            for pid, project in visible.items():
                participants = [
                    agents[r[0]]
                    for r in db.execute(
                        "SELECT agent_uid FROM memory_participants WHERE project_id=? ORDER BY first_seen", (pid,)
                    )
                ]
                for row in db.execute(
                    """SELECT * FROM memory_files WHERE project_id=? AND content_hash IS NOT NULL
                      ORDER BY memory_type DESC,memory_date DESC,updated_at DESC""",
                    (pid,),
                ):
                    day = row["memory_date"]
                    if agent_uid and row["agent_uid"] != agent_uid or memory_type and row["memory_type"] != memory_type:
                        continue
                    if date_from and (not day or day < str(date_from)) or date_to and (not day or day > str(date_to)):
                        continue
                    result.append(
                        dict(
                            **project,
                            file_id=row["file_id"],
                            memory_type=row["memory_type"],
                            memory_date=day,
                            agent=agents.get(row["agent_uid"]),
                            participants=participants,
                            updated_at=row["updated_at"],
                        )
                    )
            return result

    def _file(self, db, visible, file_id, project_id):
        row = db.execute(
            "SELECT * FROM memory_files WHERE file_id=? AND project_id=?", (file_id, project_id or self.ctx.project_id)
        ).fetchone()
        if not row or row["project_id"] not in visible:
            raise PermissionError("Memory unavailable")
        return row, catalog_path(db, row)

    def get_content(self, file_id, project_id=None, include_archived=False):
        with self.authorized(include_archived) as (db, visible):
            row, path = self._file(db, visible, file_id, project_id)
            content = path.read_text(encoding="utf8")
            if (
                row["memory_type"] == "long_term"
                and row["project_id"] != self.ctx.project_id
                and self.ctx.source != "browser"
            ):
                content = facts(content, long_term=True, methods_only=True)
            return dict(file_id=file_id, content=content, **visible[row["project_id"]])

    def delete_daily(self, file_id, project_id=None):
        with self.authorized() as (db, visible):
            row, path = self._file(db, visible, file_id, project_id)
            if row["memory_type"] != "detail" or visible[row["project_id"]]["status"] != "active":
                raise PermissionError("Read-only memory")
            # Retire derived chunks in the same transaction as the catalog row.
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunks'").fetchone():
                db.execute("DELETE FROM chunks WHERE path=?", (file_id,))
                db.execute("DELETE FROM files WHERE path=?", (file_id,))
            path.unlink()
            db.execute("DELETE FROM memory_files WHERE file_id=?", (file_id,))

    def highlights(self):
        files = self.files(memory_type="long_term")
        return self.get_content(files[0]["file_id"])["content"] if files else ""

    def append(self, text, *, event_id=None, occurred_at=None):
        body = facts(text)
        if not body:
            return False
        stamp = occurred_at or self.ctx.occurred_at
        day = stamp.date().isoformat()
        event = digest(event_id) if event_id else self.ctx.event_id

        def update(old):
            title, _, rest = body.partition("\n")
            return old + f"\n## {stamp:%H:%M:%S} · {title}\n{rest}\n"

        return self._write(day, update, event_id=event)

    def merge(self, text, version, sources, fingerprint):
        additions = facts(text, long_term=True)
        if not additions:
            return False

        def update(old):
            if digest(old) != version:
                raise FileExistsError("Highlights changed")
            seen = set(old.splitlines())
            fresh = [line for line in additions.splitlines() if line not in seen]
            if not fresh:
                return old
            return old + "\n" + "\n".join(fresh) + "\n"

        return self._write(None, update, sources=sources, fingerprint=fingerprint)

    def _write(self, day, update, *, event_id=None, sources=(), fingerprint=None):
        # Keep local writers in order between the intent commit and publication.
        # A different process can win that gap. Retry against its latest body.
        with projects._lock:
            for _ in range(5):
                result = self._try_write(day, update, event_id, sources, fingerprint)
                if result is not None:
                    return result
        raise RuntimeError("Concurrent memory writers")

    def _try_write(self, day, update, event_id, sources, fingerprint):
        ctx = self.ctx
        # Persist only the event, provenance and expected hashes before writing.
        # No draft or duplicate Markdown body is stored in the catalog.
        with self.authorized() as (db, visible):
            if visible.get(ctx.project_id, {}).get("status") != "active":
                raise PermissionError("Project not writable")
            key = db.execute(
                "SELECT storage_key FROM memory_projects WHERE project_id=?", (ctx.project_id,)
            ).fetchone()[0]
            agent = db.execute("SELECT storage_key FROM memory_agents WHERE agent_uid=?", (ctx.agent_uid,)).fetchone()[
                0
            ]
            rel = f"details/{key}/{agent}/{day}.md" if day else f"long_term/{key}.md"
            now = time.time()
            db.execute(
                """INSERT OR IGNORE INTO memory_files
                (file_id,project_id,agent_uid,memory_type,memory_date,relative_path,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?)""",
                (
                    uuid.uuid4().hex,
                    ctx.project_id,
                    ctx.agent_uid if day else None,
                    "detail" if day else "long_term",
                    day,
                    rel,
                    now,
                    now,
                ),
            )
            row = db.execute(
                "SELECT * FROM memory_files WHERE relative_path=? AND project_id=?", (rel, ctx.project_id)
            ).fetchone()
            if not row:
                raise PermissionError("File no longer available")
            path = catalog_path(db, row)
            old = path.read_text(encoding="utf8") if path.exists() or row["content_hash"] else ""
            fid = row["file_id"]
            before = digest(old)
            catalog.settle_entry(db, fid, before)
            if (
                event_id
                and db.execute(
                    "SELECT 1 FROM memory_entries WHERE file_id=? AND event_id=?", (fid, event_id)
                ).fetchone()
            ):
                return False
            body = update(old)
            if body == old:
                if fingerprint:
                    db.execute(
                        "UPDATE memory_projects SET dream_hash=? WHERE project_id=?", (fingerprint, ctx.project_id)
                    )
                return False
            after = digest(body)
            event = event_id or after
            start = old.count("\n") + 2
            end = len(body.rstrip().splitlines())
            db.execute(
                "INSERT INTO memory_entries VALUES(?,?,?,?,?,?,?)",
                (fid, event, start, end, json.dumps(list(sources)), before, after),
            )
        with self.authorized() as (db, visible):
            if visible.get(ctx.project_id, {}).get("status") != "active":
                raise PermissionError("Project no longer writable")
            row, path = self._file(db, visible, fid, ctx.project_id)
            if not db.execute(
                "SELECT 1 FROM memory_entries WHERE file_id=? AND event_id=? AND after_hash=?", (fid, event, after)
            ).fetchone():
                return None
            current = path.read_text(encoding="utf8") if path.exists() or row["content_hash"] else ""
            if digest(current) != before:
                raise FileExistsError("Memory changed before publication")
            _publish(path, body)
            catalog.settle_entry(db, fid, after)
            if fingerprint:
                db.execute("UPDATE memory_projects SET dream_hash=? WHERE project_id=?", (fingerprint, ctx.project_id))
            return True
