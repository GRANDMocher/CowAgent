"""Keep centralized and retired memory paths out of general file tools."""

from __future__ import annotations

import os
import re
from typing import List, Optional

from common.utils import expand_path

MEMORY_DIR_NAME = "memory"
MEMORY_FILE_NAME = "MEMORY.md"


def _real(path: str) -> str:
    """展开 ~ 并解析符号链接，保留路径原始大小写（用于展示与写回保护列表）。"""
    return os.path.realpath(expand_path(str(path)))


def _key(path: str) -> str:
    """用于比较的规范形式：在 Windows 上忽略大小写。"""
    return os.path.normcase(_real(path))


def _mentions_memory(real_path: str) -> bool:
    """快速预筛：路径里至少出现 memory 目录或 MEMORY.md 文件名才继续检查。"""
    parts = [p for p in real_path.replace("\\", "/").split("/") if p]
    if any(p.lower() in (MEMORY_DIR_NAME, "agent_memory") for p in parts):
        return True
    return bool(parts) and parts[-1].lower() == MEMORY_FILE_NAME.lower()


def agent_memory_paths(workspace: str) -> List[str]:
    """指定智能体工作区内的记忆区域（memory/ 与 MEMORY.md）。"""
    if not workspace:
        return []
    base = expand_path(str(workspace))
    return [os.path.join(base, MEMORY_DIR_NAME), os.path.join(base, MEMORY_FILE_NAME)]


def _other_workspaces(own_workspace: str) -> List[str]:
    own = _key(own_workspace)
    seen = {own}
    out: List[str] = []
    try:
        from agent.registry import get_agent_registry

        profiles = get_agent_registry().list(include_disabled=True)
    except Exception:
        return out
    for profile in profiles:
        workspace = getattr(profile, "workspace", "")
        if not workspace:
            continue
        key = _key(workspace)
        if key in seen:
            continue
        seen.add(key)
        out.append(workspace)
    return out


def foreign_memory_paths(own_workspace: Optional[str]) -> List[str]:
    """所有其他智能体的记忆区域（真实路径，保留原始大小写）。"""
    from common.state_dir import instance_root

    guarded = [str(instance_root() / "agent_memory")]
    if not own_workspace:
        return guarded
    guarded.extend(agent_memory_paths(own_workspace))
    seen = set()
    for workspace in _other_workspaces(str(own_workspace)):
        for path in agent_memory_paths(workspace):
            real = _real(path)
            key = os.path.normcase(real)
            if key not in seen:
                seen.add(key)
                guarded.append(real)
    return guarded


def foreign_memory_hit(
    path: str,
    cwd: Optional[str] = None,
    own_workspace: Optional[str] = None,
) -> Optional[str]:
    """若 ``path`` 落在其他智能体的记忆区域，返回命中的真实路径，否则 None。"""
    if not path:
        return None
    raw = expand_path(str(path))
    absolute = raw if os.path.isabs(raw) else os.path.join(cwd or os.getcwd(), raw)
    real = _real(absolute)
    if not _mentions_memory(real):
        return None
    real_key = os.path.normcase(real)
    for guarded in foreign_memory_paths(own_workspace):
        guarded_key = os.path.normcase(guarded)
        if real_key == guarded_key or real_key.startswith(guarded_key + os.sep):
            return real
    return None


def foreign_memory_message(path: str, own_workspace: Optional[str] = None) -> str:
    return "Memory is protected. Use project memory tools with authorized file IDs."


def protected_memory(path):
    """Shared guard for previews, uploads and file tools, including aliases."""
    if not path:
        return False
    real = _real(str(path))
    parts = real.replace("\\", "/").casefold().split("/")
    if (
        "agent_memory" in parts
        or parts[-1] == "memory.md"
        or re.search(r"/memory/\d{4}-\d\d-\d\d\.md$", real.replace("\\", "/"), re.I)
    ):
        return True
    # The full-text database is not a knowledge document or a downloadable asset.
    if parts[-1].startswith("index.db"):
        from common.state_dir import KNOWLEDGE_INDEX_FILES, knowledge_dir

        if parts[-1] in KNOWLEDGE_INDEX_FILES and _key(os.path.dirname(real)) == _key(knowledge_dir()):
            return True
    if "memory" not in parts:
        return False
    from common.state_dir import instance_root

    root = str(instance_root())
    return bool(
        foreign_memory_hit(real, own_workspace=root)
        or (os.path.normcase(real).startswith(os.path.normcase(root + os.sep)) and "users" in parts)
    )


def requires_memory_sandbox():
    """A shell running as the host account cannot enforce per-user membership."""
    from agent import users
    from config import base_conf
    from agent.registry import get_agent_registry

    try:
        return len(users.list_users(base_conf(), for_update=True)) > 1 or any(
            p.user_id != users.DEFAULT_USER_ID for p in get_agent_registry().list()
        )
    except Exception:
        return True
