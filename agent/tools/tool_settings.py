"""内置工具的全局启停状态。

与 skills_config.json 的技能开关对应：这里只记录「团队管理 - 能力 - 工具」
里的全局开关，Agent 装配工具时读取它；每个智能体的 profile.tools 仍在
此基础上做二次筛选。
"""

from __future__ import annotations

import json
import os
import threading
from typing import Any, Dict, Set

from common.atomic_write import write_json_atomic
from common.log import logger

_lock = threading.Lock()


def _config_path() -> str:
    from common.state_dir import tools_config_file

    return str(tools_config_file())


def _read_config() -> Dict[str, Any]:
    """读取配置；文件不存在或损坏时返回空字典，避免阻塞界面展示。"""
    path = _config_path()
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
    except Exception as e:
        logger.warning(f"[ToolSettings] 读取工具开关配置失败: {e}")
        return {}
    if not isinstance(data, dict):
        logger.warning("[ToolSettings] 工具开关配置格式异常，已忽略")
        return {}
    return data


def _entry_enabled(entry: Any, default: bool = True) -> bool:
    if isinstance(entry, dict):
        value = entry.get("enabled", default)
        return value if isinstance(value, bool) else default
    if isinstance(entry, bool):
        return entry
    return default


def disabled_tool_names() -> Set[str]:
    """当前被全局关闭的内置工具名称集合。"""
    return {
        name for name, entry in _read_config().items()
        if not _entry_enabled(entry)
    }


def set_tool_enabled(name: str, enabled: bool) -> None:
    """写入单个工具的启停状态并原子落盘。"""
    path = _config_path()
    with _lock:
        data = _read_config()
        entry = data.get(name)
        if not isinstance(entry, dict):
            entry = {}
        entry["enabled"] = bool(enabled)
        data[name] = entry
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        write_json_atomic(path, data)
