"""Safe configuration and core-file management for agent workspaces."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
from dataclasses import replace
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional

from agent import team
from agent.external.spec import keep_masked_env, masked_engine, normalise_engine
from agent.registry import AgentProfile, AgentRegistry
from agent.users import DEFAULT_USER_ID, list_users, user_exists
from common.log import logger
from common.utils import expand_path


CORE_FILES = ("AGENT.md", "USER.md", "RULE.md", "MEMORY.md", "BOOTSTRAP.md")
# 每个模拟用户都有的默认智能体名称。
DEFAULT_AGENT_NAME = "CowAgent"
# A digital twin's persona lives in AVATAR.md and it never has a USER.md.
AVATAR_CORE_FILES = ("AVATAR.md", "RULE.md", "MEMORY.md", "BOOTSTRAP.md")
MAX_CORE_FILE_BYTES = 1024 * 1024

# What a cloned Agent starts from: how it behaves, not what it learned.
# MEMORY.md is excluded because it is what the source Agent learned about its
# user, and .env, the session database and the shared asset directories are
# excluded because copying them would fork credentials, hand one Agent another's
# conversations, and put the skill library into N places that then drift.
# The skill selection is carried over by ``create_agent`` instead.
CLONED_FILES = ("AGENT.md", "USER.md", "RULE.md", "BOOTSTRAP.md")
AVATAR_CLONED_FILES = ("AVATAR.md", "RULE.md", "BOOTSTRAP.md")

# The keys this service owns. Anything else in the settings it is handed
# belongs to another console page and is never written from here.
ROSTER_KEYS = team.TEAM_KEYS
_UNSET = object()


class AgentAdminError(ValueError):
    pass


class StaleAgentFileError(AgentAdminError):
    pass


class StaleRosterError(AgentAdminError):
    """Raised when the roster changed between the caller's read and its write."""


def _revision(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _with_field(text: str, labels: str, value: str) -> str:
    """``text`` with the first ``- **<label>**:`` line set to ``value``; unchanged if it has none."""
    return re.sub(rf"^(- \*\*(?:{labels})\*\*:).*$", lambda m: f"{m.group(1)} {value}",
                  text, count=1, flags=re.MULTILINE)


def _with_name(persona: str, name: str) -> str:
    """The persona with its name placeholder filled in, if it has one."""
    return _with_field(persona, "名字|Name", name)


def _roster_revision(settings: Mapping) -> str:
    """Revision over the Agent-owned slice of the config only.

    Scoped rather than whole-file so that saving an unrelated setting from
    another page does not invalidate an Agents page that is merely open, while
    two concurrent roster edits still conflict.
    """
    scoped = {key: settings.get(key) for key in ROSTER_KEYS}
    return _revision(
        json.dumps(scoped, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    )


def _is_strictly_within(inner: Path, outer: Path) -> bool:
    if inner == outer:
        return False
    try:
        inner.relative_to(outer)
    except ValueError:
        return False
    return True


# Conversation tables that carry an agent_id column.
_AGENT_SCOPED_TABLES = ("messages", "runs", "artifacts", "sessions")


def _forget_agent_conversations(agent_id: str):
    """Erase a deleted Agent's rows from the shared conversation file.
    
    Conversations live in the default Agent's index.db, scoped by agent_id, so
    they outlive the deleted workspace. Returns the number of rows removed and
    raises if the sweep could not run, so the caller can report it.
    """
    if not agent_id:
        return 0

    from agent.memory.conversation_store import get_conversation_store

    # Rows are matched by agent_id; the default Agent's handle is the shared file itself.
    conn = get_conversation_store()._connect()
    removed = 0
    try:
        with conn:
            for table in _AGENT_SCOPED_TABLES:
                cursor = conn.execute(f"DELETE FROM {table} WHERE agent_id = ?", (agent_id,))
                removed += cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else 0
    finally:
        conn.close()
    return removed


class AgentAdminService:
    """Manage profiles without ever deleting an agent workspace implicitly."""

    def __init__(self, config_path: str, settings: Optional[Mapping] = None):
        self.config_path = Path(config_path)
        self._settings = dict(settings) if settings is not None else None
        self._lock = threading.RLock()

    def _load(self) -> Dict:
        """Deployment settings with the roster overlaid on top.

        Callers want one mapping to hand to ``AgentRegistry.from_config``, and
        should not have to know that the two halves come from different files.
        """
        if self._settings is not None:
            return team.resolve(self._settings)
        if not self.config_path.exists():
            return {}
        with self.config_path.open("r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            raise AgentAdminError("config root must be an object")
        # Values injected via environment at startup never reach config.json.
        from config import conf

        live = conf()
        for key in ("default_agent_name", "default_agent_description"):
            if not data.get(key) and live.get(key):
                data[key] = live[key]
        return team.resolve(data)

    def _write(self, settings: Dict) -> None:
        """Persist the roster. ``config.json`` is not touched beyond retiring it.

        Only the roster keys are ever ours to write (``_commit`` enforces it),
        so the rest of ``settings`` is here to say where the file goes.
        """
        stored = dict(settings)
        if stored.get("agents"):
            stored["agents"] = team.compact(
                stored["agents"], settings, stored.get("default_agent_id") or ""
            )
        team.write(settings, stored)
        team.retire_legacy(self.config_path if self._settings is None else None)
        if self._settings is not None:
            self._settings = {
                key: value
                for key, value in settings.items()
                if key not in team.TEAM_KEYS
            }

    def _commit(self, updates: Mapping, revision: Optional[str] = None) -> Dict:
        """Apply the roster keys onto whatever is stored right now.

        Writing back a whole snapshot taken before the edit would drop any
        change another page made in between, so only the owned keys are written,
        and they are applied to a fresh read rather than to that snapshot.
        """
        current = self._load()
        if revision is not None and _roster_revision(current) != revision:
            raise StaleRosterError(
                "the Agent list changed since it was loaded; refresh before saving"
            )
        for key in updates:
            if key not in ROSTER_KEYS:
                raise AgentAdminError(f"refusing to write unowned config key: {key}")
        merged = dict(current)
        merged.update(updates)
        self._write(merged)
        return merged

    @staticmethod
    def _registry(settings: Mapping) -> AgentRegistry:
        return AgentRegistry.from_config(settings)

    @staticmethod
    def _explicit_profiles(settings: Dict, registry: AgentRegistry) -> list:
        raw_agents = settings.get("agents")
        if raw_agents:
            return [dict(item) for item in raw_agents]
        return [registry.get().to_dict()]

    @staticmethod
    def _instance_root(settings: Mapping) -> Path:
        return Path(
            AgentAdminService._normalise_workspace(
                settings.get("agent_workspace") or "~/cow"
            )
        )

    def snapshot(self) -> Dict:
        with self._lock:
            settings = self._load()
            registry = self._registry(settings)
            default_id = registry.default_agent_id
            agents = []
            for profile in registry.list():
                data = self._public(profile)
                agents.append(data)
            return {
                "default_agent_id": default_id,
                "agents": agents,
                "channel_instances": list(settings.get("channel_instances") or []),
                "revision": _roster_revision(settings),
            }

    @staticmethod
    def _normalise_workspace(workspace: str) -> str:
        if not isinstance(workspace, str) or not workspace.strip():
            raise AgentAdminError("workspace is required")
        return str(Path(expand_path(workspace.strip())).resolve(strict=False))

    @staticmethod
    def _configured_default_files(settings: Mapping, owner_id: str, kind: str) -> Dict[str, str]:
        """Initial file overrides saved by one simulated user.

        Default user overrides live in the global config; every other user has
        a personal overlay under ``users/<id>/config.json``. Only non-empty
        strings for the files this kind owns are used; anything else falls back
        to the built-in template.
        """
        from agent.prompt.workspace import DEFAULT_FILES_BY_KIND

        if owner_id == DEFAULT_USER_ID:
            data = settings
        else:
            from agent.user_settings import load_user_overlay

            data = load_user_overlay(settings, owner_id)
        raw = data.get(f"{kind}_default_files") if isinstance(data, Mapping) else None
        if not isinstance(raw, Mapping):
            return {}
        allowed = DEFAULT_FILES_BY_KIND.get(kind, ())
        return {
            name: raw.get(name)
            for name in allowed
            if isinstance(raw.get(name), str) and raw.get(name).strip()
        }

    @staticmethod
    def _bootstrap_workspace(
        workspace: str, kind: str = "agent", default_files: Optional[Mapping[str, str]] = None
    ) -> None:
        """Create only what belongs to this Agent alone.

        Deliberately does not create ``skills/`` or ``knowledge/``: an Agent opts
        out of the shared copy by *having* that directory, so creating them empty
        would cut every new Agent off from all installed skills and knowledge.
        ``ensure_workspace`` already scaffolds those through ``state_dir``, which
        lands them on the shared copy.
        """
        from agent.prompt import ensure_workspace
        from common import state_dir

        ensure_workspace(workspace, create_templates=True, kind=kind, default_files=default_files)
        state_dir.scheduler_file(base=workspace).parent.mkdir(
            parents=True, exist_ok=True
        )

    @staticmethod
    def _copy_avatar_file(source_id: str, target_id: str) -> bool:
        """复制已上传的头像文件；来源没有图片时返回 False。"""
        from common.state_dir import shared_root

        base = shared_root() / "avatars"
        for suffix in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
            src = base / f"{source_id}{suffix}"
            if not src.is_file():
                continue
            try:
                base.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, base / f"{target_id}{suffix}")
                return True
            except OSError as e:
                logger.warning(
                    f"[AgentAdmin] Could not copy avatar {src} for '{target_id}': {e}"
                )
                return False
        return False

    @staticmethod
    def _remove_avatar_files(agent_id: str) -> None:
        from common.state_dir import shared_root

        base = shared_root() / "avatars"
        for suffix in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
            target = base / f"{agent_id}{suffix}"
            if target.is_file():
                try:
                    target.unlink()
                except OSError:
                    pass

    @staticmethod
    def _blank_default_workspace(workspace: str) -> None:
        """为默认智能体准备空白工作区：核心文件留空，不套用默认模板。"""
        from agent.prompt.workspace import (
            DEFAULT_FILES_BY_KIND,
            WORKSPACE_KIND_AGENT,
            ensure_workspace,
        )
        from common import state_dir

        root = Path(workspace)
        root.mkdir(parents=True, exist_ok=True)
        for filename in DEFAULT_FILES_BY_KIND[WORKSPACE_KIND_AGENT]:
            # BOOTSTRAP.md 是首次对话的引导模板，默认智能体不需要它。
            if filename == "BOOTSTRAP.md":
                continue
            target = root / filename
            if not target.exists():
                target.write_text("", encoding="utf-8")
        # 核心文件已存在，ensure_workspace 不会覆盖它们，只补齐目录结构。
        ensure_workspace(workspace, create_templates=True, kind=WORKSPACE_KIND_AGENT)
        state_dir.scheduler_file(base=workspace).parent.mkdir(
            parents=True, exist_ok=True
        )

    @staticmethod
    def _user_default_profile(
        registry: AgentRegistry, owner_id: str
    ) -> Optional[AgentProfile]:
        """找出某用户的默认智能体：带有标记，或就是实例默认智能体。"""
        for profile in registry.list(include_disabled=True):
            owner = profile.user_id or DEFAULT_USER_ID
            if owner != owner_id:
                continue
            if profile.default_for_user or profile.id == registry.default_agent_id:
                return profile
        return None

    @staticmethod
    def _user_default_agent_id(owner_id: str, taken: set) -> str:
        """生成未占用的默认智能体 ID；默认用户沿用内置的 ``default``。"""
        base = "default" if owner_id == DEFAULT_USER_ID else f"default-{owner_id}"
        candidate = base[:64]
        if candidate not in taken:
            return candidate
        for index in range(2, 1000):
            suffix = f"-{index}"
            candidate = base[:64 - len(suffix)] + suffix
            if candidate not in taken:
                return candidate
        raise AgentAdminError("cannot allocate an id for the default agent")

    def ensure_user_default_agent(
        self, user_id: str, revision: str = None
    ) -> Optional[Dict]:
        """确保某用户拥有默认智能体 CowAgent；缺失时自动创建。

        默认智能体核心文件为空白、不套用默认模板；已有默认智能体则只补标记。
        返回该智能体的公开信息；用户不存在时返回 None。
        """
        owner_id = str(user_id or "").strip()
        if not owner_id:
            return None
        with self._lock:
            settings = self._load()
            if not user_exists(settings, owner_id):
                return None
            registry = self._registry(settings)
            existing = self._user_default_profile(registry, owner_id)
            if existing is not None:
                if not existing.default_for_user:
                    updated = replace(existing, default_for_user=True)
                    registry.upsert(updated)
                    self._commit(
                        {
                            "agents": [item.to_dict() for item in registry.list()],
                            "default_agent_id": registry.default_agent_id,
                        },
                        revision,
                    )
                    return self._public(updated)
                return self._public(existing)

            taken = {profile.id for profile in registry.list(include_disabled=True)}
            agent_id = self._user_default_agent_id(owner_id, taken)
            sanctioned = self._instance_root(settings) / "agents" / agent_id
            workspace = str(sanctioned)
            destination = Path(workspace)
            if destination.exists() and any(destination.iterdir()):
                raise AgentAdminError(
                    f"workspace for default agent is not empty: {workspace}"
                )
            created_destination = not destination.exists()
            try:
                self._blank_default_workspace(workspace)
                profile = AgentProfile(
                    id=agent_id,
                    name=DEFAULT_AGENT_NAME,
                    workspace=workspace,
                    default_for_user=True,
                    user_id=owner_id,
                )
                registry.upsert(profile)
                profiles = self._explicit_profiles(settings, self._registry(settings))
                profiles.append(profile.to_dict())
                candidate = dict(settings)
                candidate["agents"] = profiles
                candidate["default_agent_id"] = registry.default_agent_id
                self._registry(candidate)
                self._commit(
                    {
                        "agents": profiles,
                        "default_agent_id": registry.default_agent_id,
                    },
                    revision,
                )
            except Exception:
                if created_destination and destination.exists():
                    shutil.rmtree(destination, ignore_errors=True)
                raise
            return self._public(profile)

    def ensure_all_user_default_agents(self) -> List[Dict]:
        """为每个模拟用户补齐默认智能体；返回本次新建的条目。"""
        settings = self._load()
        created: List[Dict] = []
        for user in list_users(settings):
            uid = str(user.get("id") or "").strip()
            if not uid:
                continue
            try:
                with self._lock:
                    existed = self._user_default_profile(
                        self._registry(self._load()), uid
                    ) is not None
                result = self.ensure_user_default_agent(uid)
                if not existed and result:
                    created.append(result)
            except Exception as e:
                logger.warning(
                    f"[AgentAdmin] Could not ensure default agent for '{uid}': {e}"
                )
        return created

    @staticmethod
    def _seed_persona(
        destination: Path, kind: str = "agent", default_files: Optional[Mapping[str, str]] = None
    ) -> None:
        from agent.prompt.workspace import (
            DEFAULT_AGENT_FILENAME,
            DEFAULT_AVATAR_FILENAME,
            effective_default_files,
        )

        defaults = effective_default_files(kind, default_files)
        if kind == "avatar":
            filename = DEFAULT_AVATAR_FILENAME
        else:
            filename = DEFAULT_AGENT_FILENAME
        target = destination / filename
        if not target.exists():
            target.write_text(defaults[filename], encoding="utf-8")

    @staticmethod
    def _seed_name(workspace: str, name: str, kind: str = "agent") -> None:
        """Write the given name into the Agent's own AGENT.md (or AVATAR.md).

        The template leaves the name as an instruction to fill in later, which
        is right for the first Agent — it is named in conversation. But an Agent
        created from the console was named in the form, and an Agent that cannot
        read its own name does not recognise being addressed by it.

        Only the placeholder is replaced, so a cloned or hand-written persona
        that already states a name is left alone.
        """
        filename = "AVATAR.md" if kind == "avatar" else "AGENT.md"
        path = Path(workspace) / filename
        try:
            original = path.read_text(encoding="utf-8")
        except OSError:
            return
        updated = _with_name(original, name)
        if updated == original:
            return
        try:
            path.write_text(updated, encoding="utf-8")
        except OSError as e:
            logger.warning(f"[AgentAdmin] Could not seed name into {path}: {e}")

    @staticmethod
    def _seed_user_profile(
        registry: AgentRegistry, destination: Path, *, cloned: bool, kind: str = "agent",
        default_files: Optional[Mapping[str, str]] = None,
    ) -> None:
        """Carry the operator profile (USER.md) into a new Agent.

        USER.md is a fact about the person running the instance, not about the
        persona, so a fresh Agent should start knowing it rather than blank. If a
        persona template was cloned it already brought its own USER.md, so this
        only fills the gap for an Agent created without a template. A user's own
        default USER.md wins over the default Agent's copy. A digital twin has no
        USER.md at all: it represents the user rather than serving them.
        """
        if kind == "avatar":
            return
        target = destination / "USER.md"
        custom = (default_files or {}).get("USER.md")
        if isinstance(custom, str) and custom.strip():
            # The bootstrap wrote the user's custom default already; an external
            # engine path has not, so fill it here without touching a clone.
            if not target.is_file():
                target.write_text(custom, encoding="utf-8")
            return
        if cloned and target.is_file():
            return
        try:
            default_ws = registry.get(require_enabled=False).workspace_path
        except Exception:
            return
        src = default_ws / "USER.md"
        if src.is_file() and src.resolve() != target.resolve():
            try:
                shutil.copy2(src, target)
            except OSError as e:
                logger.warning(f"[AgentAdmin] Could not seed USER.md into {target}: {e}")

    @staticmethod
    def _make_own_skills(destination: Path) -> None:
        """Give a brand-new Agent its own skill set (opt out of shared).

        Presence of the directory is what opts an Agent out of the shared copy,
        so an empty ``skills/`` is enough: the Agent then starts with no shared
        skills and installs its own.
        """
        sdir = destination / "skills"
        try:
            sdir.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            logger.warning(f"[AgentAdmin] Could not create own skills for {destination}: {e}")

    @staticmethod
    def _clone_persona(source: Path, destination: Path, kind: str = "agent") -> None:
        """Copy how an Agent behaves, and nothing else.

        A whole-tree copy is wrong in every direction here: the default Agent's
        workspace is the instance root, so it contains every other Agent's
        workspace and the shared asset library, and copying it into a directory
        beneath itself recurses until the filesystem refuses the path length.
        """
        filenames = AVATAR_CLONED_FILES if kind == "avatar" else CLONED_FILES
        for filename in filenames:
            candidate = source / filename
            if candidate.is_file():
                shutil.copy2(candidate, destination / filename)

    def _reject_overlapping_workspace(
        self, workspace: Path, registry: AgentRegistry, sanctioned: Path
    ) -> None:
        """Refuse a workspace nested in another Agent's, or containing one.

        The one nesting that is fine is the layout the registry itself derives,
        ``<instance root>/agents/<id>``, which necessarily sits inside the
        default Agent's workspace. Anything else makes one Agent's files
        reachable from another's root, so recursive work such as backup, clone
        or a workspace file listing would treat two Agents as one.
        """
        if workspace == sanctioned:
            return
        for profile in registry.list():
            other = Path(profile.workspace)
            if _is_strictly_within(workspace, other):
                raise AgentAdminError(
                    f"workspace sits inside agent '{profile.id}' workspace; "
                    f"use {sanctioned} or a path outside it"
                )
            if _is_strictly_within(other, workspace):
                raise AgentAdminError(
                    f"workspace contains agent '{profile.id}' workspace; "
                    f"use {sanctioned} or a path outside it"
                )

    @staticmethod
    def _asset_list(value, field: str) -> Optional[List[str]]:
        if value is None:
            return None
        if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
            raise AgentAdminError(f"{field} must be a list of strings")
        return [x.strip() for x in value if x.strip()]

    def create_agent(
        self,
        agent_id: str,
        name: str,
        workspace: str = None,
        clone_from: str = None,
        description: str = None,
        avatar: str = None,
        skills: Optional[Iterable[str]] = None,
        tools: Optional[Iterable[str]] = None,
        knowledge: Optional[Iterable[str]] = None,
        skill_mode: str = None,
        engine: Optional[Mapping] = None,
        kind: str = "agent",
        revision: str = None,
        user_id: str = None,
    ) -> Dict:
        if kind not in ("agent", "avatar"):
            raise AgentAdminError("kind must be 'agent' or 'avatar'")
        owner_id = str(user_id or "").strip() or DEFAULT_USER_ID
        if not user_exists(self._load(), owner_id):
            raise AgentAdminError(f"unknown user: {owner_id}")
        if kind == "avatar" and engine:
            raise AgentAdminError("a digital twin cannot run on an external engine")
        if skill_mode not in (None, "shared", "own"):
            raise AgentAdminError("skill mode must be 'shared' or 'own'")
        if engine:
            engine = self._engine(engine)
            # The engine brings its own persona and tools; CowAgent's skills
            # are picked for it one by one, starting from none.
            clone_from = None
            skills = [] if skills is None else skills
            knowledge = None
            skill_mode = None
        else:
            engine = None
        with self._lock:
            settings = self._load()
            registry = self._registry(settings)

            try:
                registry.get(agent_id, require_enabled=False)
            except KeyError:
                pass
            else:
                raise AgentAdminError(f"agent '{agent_id}' already exists")


            # An omitted workspace is the common case: what a new Agent needs is
            # a name and a persona, so the console does not ask for a path.
            sanctioned = self._instance_root(settings) / "agents" / agent_id
            workspace = (
                self._normalise_workspace(workspace)
                if workspace
                else str(sanctioned)
            )
            destination = Path(workspace)
            self._reject_overlapping_workspace(destination, registry, sanctioned)

            # A workspace pointing at an existing *file* would otherwise blow
            # up below with a bare NotADirectoryError from iterdir() instead
            # of the guided AgentAdminError the API layer maps for the console.
            if destination.exists() and not destination.is_dir():
                raise AgentAdminError("workspace must be a directory")
            if destination.exists() and any(destination.iterdir()):
                raise AgentAdminError("workspace must be empty for a new agent")

            source: Optional[Path] = None
            if clone_from:
                source_profile = registry.get(clone_from, require_enabled=False)
                # 默认智能体（各用户的 CowAgent）与数字分身不能复制。
                if source_profile.default_for_user or clone_from == registry.default_agent_id:
                    raise AgentAdminError("the default agent cannot be copied")
                if source_profile.kind != "agent":
                    raise AgentAdminError("a digital twin cannot be copied")
                if source_profile.kind != kind:
                    raise AgentAdminError(
                        f"cannot clone a {kind} from '{clone_from}' ({source_profile.kind})"
                    )
                source = source_profile.workspace_path
                if not source.is_dir():
                    raise AgentAdminError(
                        f"source workspace for '{clone_from}' does not exist"
                    )
                # Whatever the caller leaves unset follows the source. Skills stay
                # a selection over the shared library, never a forked skills/.
                if description is None:
                    description = source_profile.description
                if skills is None and source_profile.skills is not None:
                    skills = list(source_profile.skills)
                if tools is None and source_profile.tools is not None:
                    tools = list(source_profile.tools)
                if knowledge is None and source_profile.knowledge is not None:
                    knowledge = list(source_profile.knowledge)
                if not engine and source_profile.is_external:
                    engine = dict(source_profile.engine)

            default_files = self._configured_default_files(settings, owner_id, kind)
            created_destination = not destination.exists()
            avatar_copied = False
            try:
                if engine:
                    # Only the persona and the user profile: the engine has its
                    # own tools, and its memory is the shared one.
                    destination.mkdir(parents=True, exist_ok=True)
                    self._seed_persona(destination, default_files=default_files)
                    self._seed_user_profile(registry, destination, cloned=False,
                                            default_files=default_files)
                    self._seed_name(workspace, name)
                else:
                    self._bootstrap_workspace(workspace, kind, default_files=default_files)
                    if source is not None:
                        self._clone_persona(source, destination, kind)
                    # USER.md describes the operator, not the persona, so it belongs
                    # to whoever runs the instance: seed every new Agent with the
                    # default's copy (unless a chosen template already supplied one),
                    # so the operator profile carries over rather than starting blank.
                    self._seed_user_profile(registry, destination, cloned=source is not None,
                                            kind=kind, default_files=default_files)
                    self._seed_name(workspace, name, kind)
                if skill_mode == "own":
                    self._make_own_skills(destination)

                # 复制来源已上传头像时，把头像文件一并复制到新智能体名下。
                if source is not None and not avatar:
                    copied = self._copy_avatar_file(clone_from, agent_id)
                    if copied:
                        avatar = "image"
                        avatar_copied = True
                profile = AgentProfile(
                    id=agent_id,
                    name=name,
                    workspace=workspace,
                    description=(description or "").strip() or None,
                    avatar=(avatar or None),
                    skills=(
                        None if skills is None else tuple(self._asset_list(list(skills), "skills"))
                    ),
                    tools=(
                        None if tools is None else tuple(self._asset_list(list(tools), "tools"))
                    ),
                    knowledge=(
                        None
                        if knowledge is None
                        else tuple(self._asset_list(list(knowledge), "knowledge"))
                    ),
                    engine=engine,
                    kind=kind,
                    user_id=owner_id,
                    default_for_user=False,
                )
                registry.upsert(profile)
                profiles = self._explicit_profiles(settings, self._registry(settings))
                profiles.append(profile.to_dict())
                candidate = dict(settings)
                candidate["agents"] = profiles
                candidate["default_agent_id"] = registry.default_agent_id
                self._registry(candidate)
                self._commit(
                    {
                        "agents": profiles,
                        "default_agent_id": registry.default_agent_id,
                    },
                    revision,
                )
            except Exception:
                if created_destination and destination.exists():
                    shutil.rmtree(destination, ignore_errors=True)
                if avatar_copied:
                    self._remove_avatar_files(agent_id)
                raise
            return self._public(profile)

    @staticmethod
    def _copy_agent_id(source_id: str, owner_id: str) -> str:
        """复制智能体的 ID：``<原ID>-<当前用户ID>``，超出长度时截断原 ID。"""
        suffix = f"-{owner_id}"
        if len(suffix) >= 64:
            raise AgentAdminError("user id is too long to build a copy id")
        base = str(source_id or "")[: 64 - len(suffix)]
        return f"{base}{suffix}"

    def copy_agent(
        self, source_id: str, revision: str = None, user_id: str = None
    ) -> Dict:
        """把指定智能体复制到当前用户名下；默认智能体与分身不可复制。"""
        owner_id = str(user_id or "").strip() or DEFAULT_USER_ID
        with self._lock:
            settings = self._load()
            if not user_exists(settings, owner_id):
                raise AgentAdminError(f"unknown user: {owner_id}")
            registry = self._registry(settings)
            source = registry.get(source_id, require_enabled=False)
            if source.default_for_user or source.id == registry.default_agent_id:
                raise AgentAdminError("the default agent cannot be copied")
            if source.kind != "agent":
                raise AgentAdminError("a digital twin cannot be copied")

            target_id = self._copy_agent_id(source.id, owner_id)
            # 目标 ID 必须全局唯一；若已在自己名下存在，说明已经复制过。
            try:
                existing = registry.get(target_id, require_enabled=False)
            except KeyError:
                existing = None
            if existing is not None:
                if (existing.user_id or DEFAULT_USER_ID) == owner_id:
                    raise AgentAdminError(
                        f"you have already copied agent '{source.id}'; "
                        "duplicate copies are not allowed"
                    )
                raise AgentAdminError(f"agent id '{target_id}' already exists")

            return self.create_agent(
                agent_id=target_id,
                name=source.name,
                clone_from=source.id,
                kind="agent",
                revision=revision,
                user_id=owner_id,
            )

    @staticmethod
    def _engine(raw) -> Dict:
        try:
            return normalise_engine(raw)
        except ValueError as e:
            raise AgentAdminError(str(e)) from None

    @staticmethod
    def _public(profile: AgentProfile) -> Dict:
        data = profile.to_dict()
        if profile.engine:
            data["engine"] = masked_engine(profile.engine)
        return data

    @staticmethod
    def _check_owner(profile: AgentProfile, user_id: Optional[str]) -> None:
        """模拟用户归属校验；未传 user_id 时保持旧调用兼容。"""
        uid = str(user_id or "").strip()
        if not uid:
            return
        owner = profile.user_id or DEFAULT_USER_ID
        if owner != uid:
            raise AgentAdminError(
                "you can only modify your own agents and digital twins"
            )

    def require_owner(self, agent_id: str, user_id: Optional[str]) -> None:
        """确认当前用户拥有 agent_id；未传 user_id 时不做限制。"""
        if not str(user_id or "").strip():
            return
        profile = self._registry(self._load()).get(agent_id, require_enabled=False)
        self._check_owner(profile, user_id)

    def update_agent(
        self,
        agent_id: str,
        *,
        name: str = None,
        enabled: bool = None,
        make_default: bool = False,
        description: str = None,
        avatar: str = None,
        model: str = None,
        bot_type: str = None,
        skills=_UNSET,
        tools=_UNSET,
        knowledge=_UNSET,
        engine=_UNSET,
        revision: str = None,
        user_id: str = None,
    ) -> Dict:
        with self._lock:
            settings = self._load()
            registry = self._registry(settings)
            current = registry.get(agent_id, require_enabled=False)
            self._check_owner(current, user_id)
            # An Agent on an external engine can move to another engine or to
            # CowAgent; one on CowAgent stays, as its own memory has no place
            # on an engine that shares the default Agent's.
            new_engine = current.engine
            to_builtin = False
            if engine is not _UNSET:
                if not current.is_external:
                    raise AgentAdminError("an agent on CowAgent cannot move to an external engine")
                if engine:
                    new_engine = keep_masked_env(self._engine(engine), current.engine)
                else:
                    new_engine, to_builtin = None, True
            if new_engine:
                if make_default:
                    raise AgentAdminError("an agent on an external engine cannot be the default")
                model = bot_type = None
            new_enabled = current.enabled if enabled is None else enabled
            if not isinstance(new_enabled, bool):
                raise AgentAdminError("enabled must be a boolean")
            new_name = current.name if name is None else name.strip()
            if not new_name:
                raise AgentAdminError("name must be a non-empty string")
            # An empty string clears the field; None leaves it alone, so the
            # console can send a partial update without wiping what it omits.
            new_avatar = current.avatar if avatar is None else (avatar.strip() or None)
            new_description = (
                current.description if description is None else (description.strip() or None)
            )
            new_model = current.model if model is None else (model.strip() or None)
            # A model without its provider would be asked of whichever vendor is
            # globally configured, so the two move together.
            new_bot_type = current.bot_type if bot_type is None else (bot_type.strip() or None)
            if not new_model:
                new_bot_type = None
            # The default Agent is the one the console's model setting is for. A
            # second answer here would mean two places to change it and no way
            # to tell which is in force, so promotion drops the Agent's own.
            if make_default and current.kind != "agent":
                raise AgentAdminError("a digital twin cannot be the default agent")
            becomes_default = make_default or agent_id == registry.default_agent_id
            if new_model and becomes_default:
                if make_default:
                    new_model = new_bot_type = None
                else:
                    raise AgentAdminError(
                        "the default agent follows the configured model; "
                        "change it in settings instead"
                    )
            # ``None`` here is a real answer ("use every shared skill"), distinct
            # from omitting the field. The handler only passes the argument when
            # the request named it.
            new_skills = (
                current.skills
                if skills is _UNSET
                else (
                    None
                    if skills is None
                    else tuple(self._asset_list(list(skills), "skills"))
                )
            )
            # An engine starts from no skills, picked one by one; on CowAgent
            # that would be an Agent without any, so it takes the shared set.
            if to_builtin and skills is _UNSET and not new_skills:
                new_skills = None
            new_tools = (
                current.tools
                if tools is _UNSET
                else (
                    None
                    if tools is None
                    else tuple(self._asset_list(list(tools), "tools"))
                )
            )
            new_knowledge = (
                current.knowledge
                if knowledge is _UNSET
                else (
                    None
                    if knowledge is None
                    else tuple(self._asset_list(list(knowledge), "knowledge"))
                )
            )
            updated = AgentProfile(
                id=current.id,
                name=new_name,
                workspace=current.workspace,
                description=new_description,
                enabled=new_enabled,
                model=new_model,
                bot_type=new_bot_type,
                avatar=new_avatar,
                skills=new_skills,
                knowledge=new_knowledge,
                engine=new_engine,
                tools=new_tools,
                kind=current.kind,
                user_id=current.user_id,
                default_for_user=current.default_for_user,
            )
            if to_builtin:
                # What CowAgent keeps there and an engine did not: its own
                # MEMORY.md and memory folder. Files already there stay.
                self._bootstrap_workspace(current.workspace)
            registry.upsert(updated)
            if not new_enabled:
                registry.set_enabled(agent_id, False)
            if make_default:
                registry.set_default(agent_id)

            profiles = [
                updated.to_dict() if item.id == agent_id else item.to_dict()
                for item in registry.list()
            ]
            candidate = dict(settings)
            candidate["agents"] = profiles
            candidate["default_agent_id"] = registry.default_agent_id
            self._commit(
                {"agents": profiles, "default_agent_id": registry.default_agent_id},
                revision,
            )
            return self._public(updated)

    def archive_agent(
        self, agent_id: str, revision: str = None, user_id: str = None
    ) -> Dict:
        return self.update_agent(
            agent_id, enabled=False, revision=revision, user_id=user_id
        )

    def delete_agent(
        self, agent_id: str, revision: str = None, user_id: str = None
    ) -> Dict:
        """Remove an Agent from the roster for good, files and all.

        The default Agent is the instance itself — its workspace is the
        instance root, holding every other Agent and the shared library — so it
        can never be deleted. For anyone else we drop the roster entry, unbind
        any channel instances that pointed at them (so those channels fall back
        to the default Agent rather than routing into the void), and delete
        their own workspace, but only when it is the layout we created
        (``<instance root>/agents/<id>``): a hand-picked path could be anywhere,
        and we will not recursively erase a directory we did not make.
        """
        with self._lock:
            settings = self._load()
            registry = self._registry(settings)
            profile = registry.get(agent_id, require_enabled=False)
            self._check_owner(profile, user_id)
            if agent_id == registry.default_agent_id or profile.default_for_user:
                raise AgentAdminError("the default agent cannot be deleted")

            profiles = [
                item.to_dict()
                for item in registry.list()
                if item.id != agent_id
            ]
            # A channel instance bound to a now-missing Agent would route
            # messages into the void, so clear those bindings (the channel keeps
            # running and falls back to the default Agent).
            instances = []
            for item in (settings.get("channel_instances") or []):
                inst = dict(item)
                if (inst.get("agent_id") or "") == agent_id:
                    inst["agent_id"] = ""
                instances.append(inst)
            candidate = dict(settings)
            candidate["agents"] = profiles
            candidate["channel_instances"] = instances
            candidate["default_agent_id"] = registry.default_agent_id
            # Validate the resulting roster before writing anything.
            self._registry(candidate)
            self._commit(
                {
                    "agents": profiles,
                    "channel_instances": instances,
                    "default_agent_id": registry.default_agent_id,
                },
                revision,
            )

            sanctioned = self._instance_root(settings) / "agents" / agent_id
            workspace = profile.workspace_path
            if workspace == sanctioned and workspace.is_dir():
                shutil.rmtree(workspace, ignore_errors=True)

            # Sweep the session-prefs store of anything still pointing at the
            # gone Agent: its own orphaned session overrides and its id lingering
            # in other conversations' team rosters. Best-effort — a hiccup here
            # must not undo a deletion that already committed.
            try:
                from agent.workspace import session_prefs

                session_prefs.forget_agent(agent_id)
            except Exception as e:
                logger.warning(f"[AgentAdmin] session prefs cleanup after delete failed: {e}")

            # The project store keys its bindings the same way and needs the same
            # sweep: an Agent's own sessions go away with its workspace, so their
            # ``{id}::*`` entries would linger forever and a new Agent reusing the
            # id would inherit them. Best-effort too, and separate so one store
            # failing cannot swallow the other's cleanup.
            try:
                from agent.workspace import project_store

                project_store.forget_agent(agent_id)
            except Exception as e:
                logger.warning(f"[AgentAdmin] project store cleanup after delete failed: {e}")

            # The avatar lives outside the workspace; a reused id must not inherit it.
            try:
                from channel.web.api.agents import delete_avatar_files

                delete_avatar_files(agent_id)
            except Exception as e:
                logger.warning(f"[AgentAdmin] avatar cleanup after delete failed: {e}")

            # Conversations live in the default Agent's shared index.db, outside the
            # deleted workspace, so a recreated Agent with the same id would inherit them.
            try:
                _forget_agent_conversations(agent_id)
            except Exception as e:
                logger.warning(
                    f"[AgentAdmin] conversation cleanup after delete failed: {e}"
                )

            return {"id": agent_id, "deleted": True}

    def prune_skill(self, skill_name: str) -> bool:
        """Drop an uninstalled skill's name from every Agent's selection.

        A per-Agent ``skills`` list references shared skills by name. When a
        skill is uninstalled that name becomes dead weight in team.json; this
        removes it so the file self-heals. An Agent that used "all" (no list)
        is untouched, and one whose list empties out keeps an empty list
        (a deliberate "none"), never silently reverting to "all".

        :return: True if any Agent's selection changed.
        """
        if not skill_name:
            return False
        with self._lock:
            settings = self._load()
            raw_agents = settings.get("agents")
            if not raw_agents:
                return False
            changed = False
            new_agents = []
            for item in raw_agents:
                entry = dict(item)
                sel = entry.get("skills")
                if isinstance(sel, list) and skill_name in sel:
                    entry["skills"] = [s for s in sel if s != skill_name]
                    changed = True
                new_agents.append(entry)
            if changed:
                self._commit({"agents": new_agents})
            return changed

    # ------------------------------------------------------------------
    # Core persona files
    # ------------------------------------------------------------------
    def _core_path(self, agent_id: str, filename: str) -> Path:
        from common import state_dir

        registry = self._registry(self._load())
        profile = registry.get(agent_id, require_enabled=False)
        allowed = AVATAR_CORE_FILES if profile.kind == "avatar" else CORE_FILES
        if filename not in allowed:
            raise AgentAdminError(f"unsupported core file: {filename}")
        workspace = profile.workspace_path.resolve()
        # Resolved through state_dir rather than joined, so the console edits the
        # same MEMORY.md the Agent reads even once that file moves under a
        # per-user root.
        if filename == "MEMORY.md":
            path = Path(state_dir.memory_file(base=workspace)).resolve()
        else:
            path = (workspace / filename).resolve()
        if path != workspace / filename and not _is_strictly_within(path, workspace):
            raise AgentAdminError("core file escapes the agent workspace")
        return path

    def read_core_file(self, agent_id: str, filename: str) -> Dict:
        with self._lock:
            path = self._core_path(agent_id, filename)
            if path.exists():
                with path.open("rb") as handle:
                    raw = handle.read(MAX_CORE_FILE_BYTES + 1)
                if len(raw) > MAX_CORE_FILE_BYTES:
                    raise AgentAdminError("core file exceeds 1 MiB")
            else:
                raw = b""
            exists = path.exists()
            return {
                "filename": filename,
                # A missing file opens on its template; saving it creates the file.
                "content": raw.decode("utf-8") if exists else self._core_template(agent_id, filename),
                "revision": _revision(raw),
                "exists": exists,
            }

    def _core_template(self, agent_id: str, filename: str) -> str:
        from agent.prompt.workspace import (
            _get_agent_template,
            _get_avatar_template,
            _get_user_template,
        )

        registry = self._registry(self._load())
        profile = registry.get(agent_id, require_enabled=False)
        if profile.kind == "avatar":
            if filename == "AVATAR.md":
                return _with_name(_get_avatar_template(), profile.name)
            return ""
        # A CowAgent workspace is created with its files; only an Agent made
        # for an external engine before it had any can be missing them.
        if not profile.engine:
            return ""
        if filename == "AGENT.md":
            return _with_name(_get_agent_template(), profile.name)
        if filename == "USER.md":
            try:
                src = registry.get(require_enabled=False).workspace_path / "USER.md"
                if src.is_file() and src.resolve() != (profile.workspace_path / "USER.md").resolve():
                    return src.read_text(encoding="utf-8")
            except Exception:
                pass
            return _get_user_template()
        # CowAgent's rules (RULE.md) describe its own workspace and memory
        # upkeep, which an external engine does not do.
        return ""

    def write_core_file(
        self,
        agent_id: str,
        filename: str,
        content: str,
        revision: str,
        user_id: str = None,
    ) -> Dict:
        if not isinstance(content, str):
            raise AgentAdminError("content must be a string")
        raw = content.encode("utf-8")
        if len(raw) > MAX_CORE_FILE_BYTES:
            raise AgentAdminError("core file exceeds 1 MiB")
        with self._lock:
            self.require_owner(agent_id, user_id)
            path = self._core_path(agent_id, filename)
            current = path.read_bytes() if path.exists() else b""
            current_revision = _revision(current)
            if revision != current_revision:
                raise StaleAgentFileError(
                    "core file changed since it was loaded; refresh before saving"
                )
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                prefix=f".{filename}.", suffix=".tmp", dir=str(path.parent)
            )
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(raw)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp_name, path)
            except Exception:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise
            return {
                "filename": filename,
                "content": content,
                "revision": _revision(raw),
                "exists": True,
            }

    def set_persona(
        self,
        agent_id: str,
        *,
        name: str = "",
        avatar: str = "",
        personality: str = "",
        user_name: str = "",
        user_id: str = None,
    ) -> Dict:
        """Apply the first-run profile form: roster name and avatar, plus the
        matching fields of AGENT.md and USER.md. Blank values are left alone.

        Filling the Agent's name also ends the conversational onboarding, which
        only runs while that placeholder is still in place.
        """
        self.require_owner(agent_id, user_id)
        name, avatar = (name or "").strip(), (avatar or "").strip()
        personality, user_name = (personality or "").strip(), (user_name or "").strip()
        if name or avatar:
            self.update_agent(
                agent_id, name=name or None, avatar=avatar or None, user_id=user_id
            )
        with self._lock:
            profile = self._registry(self._load()).get(agent_id, require_enabled=False)
        # A fresh install writes its files on the first chat; this form comes before it.
        if not profile.is_external:
            self._bootstrap_workspace(str(profile.workspace_path))
        if profile.kind == "avatar":
            edits = (
                ("AVATAR.md", (("名字|Name", name), ("性格|Personality", personality))),
            )
        else:
            edits = (
                ("AGENT.md", (("名字|Name", name), ("性格|Personality", personality))),
                ("USER.md", (("称呼|Preferred name", user_name),)),
            )
        written = []
        for filename, fields in edits:
            if not any(value for _, value in fields):
                continue
            current = self.read_core_file(agent_id, filename)
            content = current["content"]
            for labels, value in fields:
                if value:
                    content = _with_field(content, labels, value)
            if content != current["content"]:
                self.write_core_file(
                    agent_id,
                    filename,
                    content,
                    current["revision"],
                    user_id=user_id,
                )
                written.append(filename)
        return {"agent_id": agent_id, "written": written}


def get_agent_admin_service() -> "AgentAdminService":
    """Build a service pointed at the instance's standard config location.

    A single helper so callers outside the web layer (the CLI plugin, cloud
    client, …) don't each re-derive the ``config.json`` path.
    """
    from config import get_data_root

    return AgentAdminService(os.path.join(get_data_root(), "config.json"))


def ensure_user_default_agent_for(
    settings: Mapping, user_id: str
) -> Optional[Dict]:
    """按给定的配置映射为用户补齐默认智能体（供添加用户时调用）。"""
    from config import get_data_root

    service = AgentAdminService(
        os.path.join(get_data_root(), "config.json"), settings=settings
    )
    return service.ensure_user_default_agent(user_id)
