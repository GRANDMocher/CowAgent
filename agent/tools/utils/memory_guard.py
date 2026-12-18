"""Cross-Agent memory write guard.

每个智能体的记忆位于自己的工作区下：``memory/`` 目录与 ``MEMORY.md``。
多个智能体的工作区可能并列存放，甚至默认智能体的工作区就是其他智能体的
父目录，因此仅靠“写入工作区内”的权限判断，无法阻止 A 在 B 的 memory/ 里
补充记忆。这里的工具函数识别“其他智能体”的记忆区域，并判断一次写入是否
落在其中，供文件工具与权限策略共同使用。
"""

from __future__ import annotations

import os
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
    if any(p.lower() == MEMORY_DIR_NAME for p in parts):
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
    if not own_workspace:
        return []
    guarded: List[str] = []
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
    if not path or not own_workspace:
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
    """拒绝写入其他智能体记忆时给模型的提示，并指明应写入自己的记忆目录。"""
    own = ""
    if own_workspace:
        try:
            own = os.path.join(_real(str(own_workspace)), MEMORY_DIR_NAME)
        except Exception:
            own = ""
    hint = f" Write to this Agent's own memory folder instead: {own}." if own else ""
    return f"'{path}' is another Agent's memory, which this Agent may not modify.{hint}"
