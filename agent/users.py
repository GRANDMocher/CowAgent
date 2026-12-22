"""模拟控制台用户（仅用于测试账号切换）。

这不是真实的登录体系：控制台只在浏览器本地记住当前用户，智能体和分身
的归属通过 profile 里的 ``user_id`` 记录。用户清单保存在实例根目录下的
``agents/users.json``，与 ``team.json`` 相邻。
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from common.atomic_write import write_text_atomic
from common.log import logger

DEFAULT_USER_ID = "HumanUserMocher"
DEFAULT_USER_NAME = "Mocher"

FILE_NAME = "users.json"
_USER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_lock = threading.RLock()


class UserStoreError(ValueError):
    """用户清单操作失败；消息可直接展示给控制台。"""


def valid_user_id(value: Any) -> bool:
    return isinstance(value, str) and bool(_USER_ID_RE.fullmatch(value))


def users_file(settings: Mapping[str, Any]) -> Path:
    from agent.team import instance_root

    return instance_root(settings) / "agents" / FILE_NAME


def _default_user() -> Dict[str, str]:
    return {"id": DEFAULT_USER_ID, "name": DEFAULT_USER_NAME}


def _clean_user(item: Any) -> Optional[Dict[str, str]]:
    if not isinstance(item, Mapping):
        return None
    user_id = str(item.get("id") or "").strip()
    name = str(item.get("name") or "").strip()
    if not valid_user_id(user_id) or not name:
        return None
    return {"id": user_id, "name": name}


def _read(settings: Mapping[str, Any]) -> List[Dict[str, str]]:
    path = users_file(settings)
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return []
    except OSError as e:
        logger.warning(f"[Users] Cannot read {path}: {e}")
        return []
    try:
        data = json.loads(raw)
    except ValueError as e:
        logger.error(f"[Users] {path} is not valid JSON: {e}")
        return []
    items = data.get("users") if isinstance(data, Mapping) else None
    users: List[Dict[str, str]] = []
    if isinstance(items, list):
        for item in items:
            user = _clean_user(item)
            if user is not None and all(u["id"] != user["id"] for u in users):
                users.append(user)
    return users


def list_users(settings: Mapping[str, Any]) -> List[Dict[str, str]]:
    """所有模拟用户；默认用户 Mocher 始终存在并排在第一位。"""
    users = [_default_user()]
    users.extend(u for u in _read(settings) if u["id"] != DEFAULT_USER_ID)
    return users


def user_exists(settings: Mapping[str, Any], user_id: str) -> bool:
    return any(u["id"] == user_id for u in list_users(settings))


def default_user_id_for(name: str) -> str:
    """默认用户 ID：HumanUser + 用户名拼音，每个音节首字母大写。

    例如 ``Mocher`` -> ``HumanUserMocher``，``张三`` -> ``HumanUserZhangSan``。
    """
    raw = str(name or "").strip()
    try:
        from pypinyin import lazy_pinyin
    except ImportError:  # pragma: no cover - requirements.txt includes pypinyin
        parts = [raw]
    else:
        parts = lazy_pinyin(raw)
    chunks = []
    for part in parts:
        cleaned = re.sub(r"[^A-Za-z0-9]+", "", str(part))
        if cleaned:
            chunks.append(cleaned[:1].upper() + cleaned[1:].lower())
    slug = "".join(chunks)
    if not slug:
        raise UserStoreError("cannot derive a user ID from this name; please enter one")
    return f"HumanUser{slug}"


def add_user(settings: Mapping[str, Any], name: str, user_id: str = "") -> Dict[str, str]:
    """添加一个模拟用户并持久化；不填写 ID 时按用户名拼音生成。"""
    name = str(name or "").strip()
    if not name:
        raise UserStoreError("user name is required")
    uid = str(user_id or "").strip() or default_user_id_for(name)
    if not valid_user_id(uid):
        raise UserStoreError(
            "user id must be 1-64 characters: letters, numbers, _ or -"
        )
    with _lock:
        users = list_users(settings)
        if any(u["id"] == uid for u in users):
            raise UserStoreError(f"user already exists: {uid}")
        user = {"id": uid, "name": name}
        users.append(user)
        path = users_file(settings)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(
            path,
            json.dumps({"users": users}, indent=4, ensure_ascii=False) + "\n",
        )
    # 新用户自动拥有默认智能体 CowAgent（核心文件空白、不可删除）。
    try:
        from agent.admin import ensure_user_default_agent_for

        ensure_user_default_agent_for(settings, uid)
    except Exception as e:
        logger.warning(f"[Users] Failed to create default agent for {uid}: {e}")
    return user
