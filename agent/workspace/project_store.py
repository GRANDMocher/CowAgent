"""Session-scoped project workspace store.

A "project workspace" is a working directory the user points a conversation at,
the way a coding agent opens a folder. It is deliberately separate from the
Agent's ``state_root`` (``~/cow``): memory, skills, MCP and the session database
stay anchored to ``state_root``, while only the *working directory* — bash cwd,
relative file paths, preview root and the ``@`` picker — follows the project.

What lives where:

- ``projects.json`` (under ``shared_root``): the session -> project mapping and
  a recents list. Instance-level config, so it sits beside the other shared
  assets rather than under one Agent.
- Projects root (``<shared_root>/projects`` by default): where "new project"
  creates folders. Browsing/opening an arbitrary directory is also allowed;
  the projects root is just a convenient default home.

Selecting nothing keeps ``project_dir == state_root``, so a session that never
picks a project behaves exactly as before.
"""

from __future__ import annotations

import os
import threading
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Dict, List, Optional

from agent.users import DEFAULT_USER_ID
from agent.workspace._session_store import load_store, save_store, session_key as _session_key
from common.log import logger

# Recents cap: enough to be useful in the picker, small enough that the file
# stays trivial to read and write on every selection.
MAX_RECENTS = 20

# Sentinel standing for "the default workspace" in the sidebar ordering, so the
# default space can be dragged among real projects instead of being pinned.
DEFAULT_SPACE_KEY = "__default__"

# A scheduled run borrows a directory without registering a project or changing
# a chat's workspace. Concurrent runs have independent context-local bindings.
_task_project: ContextVar[Optional[tuple[str, str]]] = ContextVar("task_project", default=None)


def _store_file() -> str:
    from common.state_dir import shared_root

    return str(shared_root() / "projects.json")


def projects_root() -> str:
    """Default home for freshly created projects.

    Configurable via ``project_workspace_root``; defaults to
    ``<shared_root>/projects``. Browsing to an arbitrary directory is still
    allowed — this only decides where "new project" lands.
    """
    from config import conf
    from common.state_dir import shared_root
    from common.utils import expand_path

    configured = conf().get("project_workspace_root")
    if configured:
        return os.path.realpath(expand_path(configured))
    return str(shared_root() / "projects")


_lock = threading.RLock()


def _load(*, for_update: bool = False) -> Dict:
    return load_store(_store_file(), for_update=for_update, recents=list, meta=dict, order=list)


def _save(data: Dict) -> None:
    save_store(_store_file(), data)


def _normalize(path: str) -> str:
    from common.utils import expand_path

    return os.path.realpath(expand_path(path or ""))


def _entry_path(entry) -> Optional[str]:
    """Older stores used bare paths for both sessions and recents."""
    path = entry.get("path") if isinstance(entry, dict) else entry
    return path if isinstance(path, str) and path.strip() and "\x00" not in path else None


def _is_member(meta: dict, user_id: str) -> bool:
    collaborators = meta.get("collaborator_ids", [])
    if not isinstance(collaborators, list):
        return False
    return user_id == meta.get("creator_user_id", DEFAULT_USER_ID) or user_id in collaborators


def _known_project(data: dict, path: str) -> bool:
    return any(
        _entry_path(entry) == path
        for entries in (data["meta"], data["recents"], data["sessions"].values(), data["order"])
        for entry in entries
    )


def _register_owner(data: dict, path: str, user_id: str) -> dict:
    """Opening the same folder again must never transfer ownership."""
    meta = data["meta"].get(path) or {}
    if not meta.get("creator_user_id"):
        # Old installations had only the default user. Preserve that ownership
        # for known paths, including projects with a session but no recent entry.
        meta["creator_user_id"] = DEFAULT_USER_ID if _known_project(data, path) else user_id
        data["meta"][path] = meta
    meta.setdefault("project_id", uuid.uuid4().hex)
    return meta


class ProjectSnapshot:
    """One consistent read per sidebar request, shared by all agents and rows."""

    def __init__(self) -> None:
        with _lock:
            self._data = _load()
        self.order = self._data["order"]
        self._paths: Dict[str, Optional[str]] = {}
        self._names: Dict[str, str] = {}

    def _existing(self, entry) -> Optional[str]:
        path = _entry_path(entry)
        if not path:
            return None
        if path not in self._paths:
            self._paths[path] = path if os.path.isdir(path) else None
        return self._paths[path]

    def project_dir(self, session_id: str, agent_id: Optional[str] = None) -> Optional[str]:
        if not session_id:
            return None
        return self._existing(self._data["sessions"].get(_session_key(session_id, agent_id)))

    def project_map(self, agent_id: Optional[str]) -> Dict[str, str]:
        prefix = _session_key("", agent_id)
        result = {}
        for key, entry in self._data["sessions"].items():
            if key.startswith(prefix):
                path = self._existing(entry)
                if path:
                    result[key[len(prefix) :]] = path
        return result

    def display_name(self, path: str) -> str:
        # Legacy session bindings can use a different spelling of the same path.
        if path not in self._names:
            self._names[path] = _display_name(self._data, os.path.realpath(path))
        return self._names[path]

    def recents(self) -> List[Dict]:
        result = []
        for entry in self._data["recents"]:
            path = self._existing(entry)
            if path:
                result.append({"path": path, "name": _display_name(self._data, path)})
        return result

    def projects(self) -> List[Dict]:
        # Preserve the original recents, metadata, order, bindings precedence.
        paths: Dict[str, None] = {}
        seen = set()
        for entries in (self._data["recents"], self._data["meta"], self.order, self._data["sessions"].values()):
            for entry in entries:
                raw = _entry_path(entry)
                if not raw or raw == DEFAULT_SPACE_KEY or raw in seen:
                    continue
                seen.add(raw)
                real = _normalize(raw)
                if self._existing(real):
                    paths[real] = None
        result = []
        for path in paths:
            item = {"path": path, "name": _display_name(self._data, path)}
            meta = self._data["meta"].get(path) or {}
            if meta.get("creator_user_id"):
                item.update(creator_user_id=meta["creator_user_id"], collaborator_ids=meta.get("collaborator_ids", []))
            result.append(item)
        return result

    def can_create_session(self, session_id: str, agent_id: Optional[str], user_id: str) -> bool:
        path = self.project_dir(session_id, agent_id)
        return not path or _is_member(self._data["meta"].get(_normalize(path)) or {}, user_id)

    def requests_for(self, user_id: str) -> List[dict]:
        """Only the two parties see a pending invitation or application."""
        result = []
        for path, meta in self._data["meta"].items():
            if not isinstance(meta, dict):
                continue
            for req in meta.get("requests", []):
                if user_id in (req["sender"], req["recipient"]):
                    result.append({**req, "path": path, "name": _display_name(self._data, path)})
        return result


def collaborate(path: str, actor: str, action: str, target: str = "", request_id: str = "") -> None:
    """Resolve the recipient and membership under the same lock as the write."""
    real = _normalize(path)
    with _lock:
        data = _load(for_update=True)
        if not path or not os.path.isdir(real) or not _known_project(data, real):
            raise ValueError("Project not found")
        meta = _register_owner(data, real, actor)
        owner = meta["creator_user_id"]
        pending = meta.setdefault("requests", [])
        if action in ("invite", "apply"):
            if action == "invite" and actor != owner:
                raise PermissionError("Only the creator can invite collaborators")
            candidate = target if action == "invite" else actor
            if not candidate or _is_member(meta, candidate):
                raise ValueError("Already a project member")
            if any(candidate in (req["sender"], req["recipient"]) for req in pending):
                raise ValueError("A request is already pending")
            pending.append(
                {
                    "id": uuid.uuid4().hex,
                    "kind": action,
                    "sender": actor,
                    "recipient": target if action == "invite" else owner,
                }
            )
        elif action in ("accept", "decline"):
            request = next((r for r in pending if r["id"] == request_id), None)
            if not request or request["recipient"] != actor:
                raise PermissionError("Request unavailable")
            if action == "accept":
                candidate = actor if request["kind"] == "invite" else request["sender"]
                if not _is_member(meta, candidate):
                    meta.setdefault("collaborator_ids", []).append(candidate)
            pending.remove(request)
        else:
            raise ValueError("Unknown collaboration action")
        _save(data)


@contextmanager
def task_project_scope(session_id: str, project_dir: Optional[str]):
    if not project_dir:
        yield
        return
    from channel.channel_instances import validate_project_dir

    # Validate again at execution time, before a missing folder can fall back
    # to the Agent workspace.
    token = _task_project.set((session_id, validate_project_dir(project_dir)))
    try:
        yield
    finally:
        _task_project.reset(token)


def memory_binding(session_id, agent_id):
    """Read the original binding strictly, even when its directory is offline."""
    task = _task_project.get()
    temporary = bool(task and task[0] == session_id)
    with _lock:
        data = _load(for_update=True)
        key = _session_key(session_id, agent_id)
        if not temporary and key not in data["sessions"]:
            return "default", "", {}, "default"
        raw = task[1] if temporary else _entry_path(data["sessions"][key])
        if not raw:
            raise PermissionError("Invalid project binding")
        path = _normalize(raw)
        if temporary and not _known_project(data, path):
            return "private", path, {}, os.path.basename(path)
        # A previously issued ID fixes the original project even if the
        # filesystem starts resolving the directory through a new symlink.
        if not temporary and isinstance(data["sessions"][key], dict):
            existing = data["sessions"][key].get("project_id")
            if existing and (data["meta"].get(path) or {}).get("project_id") != existing:
                raise PermissionError("Project registration changed")
        if not (data["meta"].get(path) or {}).get("project_id"):
            _register_owner(data, path, DEFAULT_USER_ID)
            _save(data)
        return "project", path, data["meta"][path], _display_name(data, path)


def get_project_dir(session_id: str, agent_id: Optional[str] = None) -> Optional[str]:
    """Missing bindings or folders fall back to the default workspace."""
    task_project = _task_project.get()
    if task_project and task_project[0] == session_id:
        return task_project[1]
    return ProjectSnapshot().project_dir(session_id, agent_id) if session_id else None


def get_project_map(agent_id: Optional[str] = None) -> Dict[str, str]:
    """Every live session binding for one agent, in a single file read."""
    return ProjectSnapshot().project_map(agent_id)


def forget_session(session_id: str, agent_id: Optional[str] = None) -> None:
    """Drop a session's binding (called when the conversation is deleted).

    The recents list is left alone: the project itself still exists and the user
    will likely open it again.
    """
    if not session_id:
        return
    key = _session_key(session_id, agent_id)
    with _lock:
        data = _load(for_update=True)
        if data["sessions"].pop(key, None) is not None:
            _save(data)


def forget_agent(agent_id: str) -> None:
    """Erase every trace of a deleted Agent from the project store.

    A deleted Agent's sessions go away with its workspace, so the bindings they
    left behind under ``{agent_id}::*`` can never be read again — they only sit
    in ``projects.json`` forever, and an Agent later created with the same id
    inherits them. Same sweep as :func:`session_prefs.forget_agent`, for the
    sibling store.

    ``recents``/``meta``/``order`` are deliberately left alone: a project is a
    directory on the user's disk, not something the Agent owned, so it stays
    reachable from the picker after the Agent is gone.
    """
    if not agent_id:
        return
    prefix = f"{agent_id}::"
    with _lock:
        data = _load(for_update=True)
        sessions = data.get("sessions") or {}
        stale = [key for key in sessions if str(key).startswith(prefix)]
        if not stale:
            return
        for key in stale:
            sessions.pop(key, None)
        _save(data)


def set_project_dir(
    session_id: str, project_dir: Optional[str], agent_id: Optional[str] = None, *, user_id: Optional[str] = None
) -> Optional[str]:
    """Bind a session to a project directory (or clear it when None/empty).

    Returns the normalized absolute path that was stored, or None when cleared.
    """
    if not session_id:
        raise ValueError("session_id is required")

    key = _session_key(session_id, agent_id)
    with _lock:
        data = _load(for_update=True)
        if not project_dir:
            data["sessions"].pop(key, None)
            _save(data)
            return None

        real = _normalize(project_dir)
        if not os.path.isdir(real):
            raise FileNotFoundError(f"Not a directory: {project_dir}")

        if user_id and not _is_member(_register_owner(data, real, user_id), user_id):
            raise PermissionError("Only project members can start a conversation")
        data["meta"].setdefault(real, {}).setdefault("project_id", uuid.uuid4().hex)
        data["sessions"][key] = {"path": real, "ts": time.time(), "project_id": data["meta"][real]["project_id"]}
        _touch_recent(data, real)
        _save(data)
        return real


def _touch_recent(data: Dict, real_path: str) -> None:
    recents = [r for r in data["recents"] if _entry_path(r) != real_path]
    recents.insert(0, {"path": real_path, "name": os.path.basename(real_path) or real_path, "ts": time.time()})
    # The picker is bounded, but evicted projects still belong in the sidebar.
    # Empty metadata is already understood by earlier versions of the store.
    for entry in recents[MAX_RECENTS:]:
        path = _entry_path(entry)
        if path:
            data["meta"].setdefault(path, {})
    data["recents"] = recents[:MAX_RECENTS]


def register_project(path: str, *, user_id: Optional[str] = None) -> str:
    """Remember an existing folder as a project without binding any session.

    The sidebar project list is built from recents/meta/order/bindings, so
    touching recents is enough to make a project created or opened from the
    "new project" dialog show up before it has any conversation. Returns the
    normalized absolute path.
    """
    if not path:
        raise ValueError("path is required")
    real = _normalize(path)
    if not os.path.isdir(real):
        raise FileNotFoundError(f"Not a directory: {path}")
    with _lock:
        data = _load(for_update=True)
        if user_id:
            _register_owner(data, real, user_id)
        data["meta"].setdefault(real, {}).setdefault("project_id", uuid.uuid4().hex)
        _touch_recent(data, real)
        _save(data)
    return real


def _display_name(data: Dict, path: str) -> str:
    """The user-facing name for a project path: rename override, else basename."""
    entry = data["meta"].get(path)
    name = entry.get("display_name") if isinstance(entry, dict) else None
    if isinstance(name, str) and name.strip():
        return name.strip()
    return os.path.basename(path.rstrip(os.sep)) or path


def display_name_for(path: str) -> str:
    """Public helper: the user-facing name for a project path (rename-aware)."""
    if not path:
        return ""
    return ProjectSnapshot().display_name(path)


def list_recents() -> List[Dict]:
    """Recently used projects, most recent first, pruning ones now gone."""
    return ProjectSnapshot().recents()


def list_projects() -> List[Dict]:
    """All known project folders, including those without conversations."""
    return ProjectSnapshot().projects()


def rename_project(path: str, display_name: str) -> str:
    """Give a project a display name without touching its folder on disk.

    Passing an empty name clears the override (falls back to the folder name).
    Returns the resulting display name.
    """
    real = _normalize(path)
    name = (display_name or "").strip()
    with _lock:
        data = _load(for_update=True)
        meta = data["meta"]
        entry = meta.get(real)
        if not isinstance(entry, dict):
            entry = {}
        if name:
            entry["display_name"] = name
            meta[real] = entry
        else:
            # Removing the label must not forget an older, inactive project.
            entry.pop("display_name", None)
        _save(data)
        return _display_name(data, real)


def delete_project(path: str, agent_id: Optional[str] = None, *, user_id: Optional[str] = None) -> int:
    """Forget a project: drop it from recents/meta/order and unbind sessions.

    Nothing on disk is removed — the folder and its files stay. Sessions bound
    to it revert to the default workspace (their binding is cleared). Returns the
    number of sessions that were unbound.

    All Agents lose this binding, including legacy bare-path entries.
    """
    real = _normalize(path)
    with _lock:
        data = _load(for_update=True)

        # Deleting the record also deletes its membership and pending invitations.
        meta = data["meta"].get(real) or {}
        if (user_id or DEFAULT_USER_ID) != (meta.get("creator_user_id") or DEFAULT_USER_ID):
            raise PermissionError("Only the creator can delete this project")
        unbound = 0
        for key, entry in list(data.get("sessions", {}).items()):
            bound = _entry_path(entry)
            if bound and os.path.normcase(_normalize(bound)) == os.path.normcase(real):
                data["sessions"].pop(key, None)
                unbound += 1

        data["recents"] = [r for r in data.get("recents", []) if _entry_path(r) != real]
        (data.get("meta") or {}).pop(real, None)
        data["order"] = [k for k in data.get("order", []) if k != real]
        from agent.memory.catalog import archiving_project

        with archiving_project(meta, real):
            _save(data)
    logger.info(f"[ProjectStore] Deleted project record: {real} (unbound {unbound} sessions)")
    return unbound


def get_order() -> List[str]:
    """User-chosen sidebar order of spaces (paths + DEFAULT_SPACE_KEY)."""
    return ProjectSnapshot().order


def set_order(order: List[str]) -> List[str]:
    """Persist the sidebar order of spaces. Unknown/blank entries are dropped."""
    cleaned: List[str] = []
    seen = set()
    for key in order or []:
        if not isinstance(key, str) or not key.strip() or "\x00" in key:
            continue
        norm = key if key == DEFAULT_SPACE_KEY else _normalize(key)
        if norm in seen:
            continue
        seen.add(norm)
        cleaned.append(norm)
    with _lock:
        data = _load(for_update=True)
        data["order"] = cleaned
        _save(data)
    return cleaned


def create_project(name: str) -> str:
    """Create a new project folder under the projects root and return its path.

    Only a bare folder name is accepted; a name containing path separators is
    rejected so this can't be used to create directories anywhere on disk.
    """
    name = (name or "").strip()
    if not name:
        raise ValueError("project name is required")
    if os.sep in name or (os.altsep and os.altsep in name) or name in (".", ".."):
        raise ValueError("project name must not contain path separators")

    root = projects_root()
    os.makedirs(root, exist_ok=True)
    target = os.path.realpath(os.path.join(root, name))
    # Defense in depth: the folder must land directly under the projects root.
    if os.path.dirname(target) != os.path.realpath(root):
        raise ValueError("invalid project name")
    if os.path.exists(target):
        raise FileExistsError(f"Project already exists: {name}")
    os.makedirs(target)
    logger.info(f"[ProjectStore] Created project: {target}")
    return target
