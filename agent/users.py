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
USER_PROFILE_FILENAME = "USER.md"
USERS_DIRNAME = "users"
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


def normalise_user_id(user_id: Optional[str]) -> str:
    """把用户 ID 规范成有效值；无效或缺失时回退到默认用户。"""
    uid = str(user_id or "").strip()
    return uid if valid_user_id(uid) else DEFAULT_USER_ID


def user_data_dir(settings: Mapping[str, Any], user_id: str) -> Path:
    """某个模拟用户的个人数据目录：``<instance_root>/users/<user_id>``。"""
    from agent.team import instance_root

    return instance_root(settings) / USERS_DIRNAME / normalise_user_id(user_id)


def user_profile_file(settings: Mapping[str, Any], user_id: str) -> Path:
    """某个模拟用户的 ``USER.md`` 路径（每个用户单独一份）。"""
    return user_data_dir(settings, user_id) / USER_PROFILE_FILENAME


def ensure_user_profile(
    settings: Mapping[str, Any], user_id: str, content: Optional[str] = None
) -> Path:
    """确保用户个人目录下存在 ``USER.md``；缺失时写入模板或指定内容。"""
    path = user_profile_file(settings, user_id)
    if path.is_file():
        return path
    if content is None:
        from agent.prompt.workspace import _get_user_template

        content = _get_user_template()
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, content, newline="")
    return path


def read_user_profile(settings: Mapping[str, Any], user_id: str) -> str:
    """读取用户个人档案内容；文件不存在或不可读时返回空字符串。"""
    try:
        return user_profile_file(settings, user_id).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def write_user_profile(settings: Mapping[str, Any], user_id: str, content: str) -> Path:
    """写入用户个人档案，保留用户目录结构。"""
    path = user_profile_file(settings, user_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, content, newline="")
    return path


def migrate_user_profiles(settings: Mapping[str, Any]) -> int:
    """把旧版各智能体工作区中的 ``USER.md`` 迁移到用户个人目录。

    每个用户只保留一份 ``users/<user_id>/USER.md``；同一用户多个智能体工作区
    里内容一致或为空白/模板的旧文件会被移除。若同一用户存在内容不同的多个
    旧文件，会保留内容不同的那几份并记录警告，避免静默丢失用户资料。

    Returns: 为新用户目录写入的档案数量（含从旧 WORKSPACE 迁移的）。
    """
    from agent import team
    from agent.prompt.workspace import _get_user_template, _is_template_placeholder
    from agent.registry import AgentRegistry

    try:
        resolved = team.resolve(settings)
        profiles = AgentRegistry.from_config(resolved).list(include_disabled=True)
    except Exception as e:
        logger.warning(f"[Users] USER.md migration skipped: cannot read roster: {e}")
        return 0

    owner_ids: List[str] = [u["id"] for u in list_users(resolved)]
    for profile in profiles:
        owner = normalise_user_id(profile.user_id)
        if owner not in owner_ids:
            owner_ids.append(owner)

    written = 0
    for owner in owner_ids:
        owned = sorted(
            (p for p in profiles if normalise_user_id(p.user_id) == owner),
            key=lambda p: (not p.default_for_user, p.id),
        )
        candidates = []
        for profile in owned:
            legacy = Path(profile.workspace) / USER_PROFILE_FILENAME
            if not legacy.is_file():
                continue
            try:
                content = legacy.read_text(encoding="utf-8").strip()
            except OSError as e:
                logger.debug(f"[Users] Could not read legacy {legacy}: {e}")
                continue
            if content and not _is_template_placeholder(content):
                candidates.append((legacy, content))

        target = user_profile_file(resolved, owner)
        if not target.is_file():
            content = candidates[0][1] if candidates else _get_user_template()
            target.parent.mkdir(parents=True, exist_ok=True)
            write_text_atomic(target, content, newline="")
            written += 1
            if candidates:
                logger.info(
                    f"[Users] Migrated USER.md for {owner} from {candidates[0][0]}"
                )
        try:
            final_content = target.read_text(encoding="utf-8").strip()
        except OSError:
            final_content = ""

        # 清理旧版 USER.md：内容已一致（或本来就是空白/模板）的直接移除。
        for profile in owned:
            legacy = Path(profile.workspace) / USER_PROFILE_FILENAME
            if not legacy.is_file():
                continue
            try:
                content = legacy.read_text(encoding="utf-8").strip()
            except OSError:
                continue
            if content and not _is_template_placeholder(content) and content != final_content:
                logger.warning(
                    f"[Users] Kept legacy {legacy} because its content differs from "
                    f"{target}; review and merge manually"
                )
                continue
            try:
                legacy.unlink()
            except OSError as e:
                logger.debug(f"[Users] Could not remove legacy {legacy}: {e}")
    if written:
        logger.info(f"[Users] Prepared {written} per-user USER.md file(s)")
    return written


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
    # 为每个用户准备独立的 USER.md（位于 users/<user_id>/ 下）。
    try:
        ensure_user_profile(settings, uid)
    except Exception as e:
        logger.warning(f"[Users] Failed to create USER.md for {uid}: {e}")
    # 新用户自动拥有默认智能体 CowAgent（核心文件空白、不可删除）。
    try:
        from agent.admin import ensure_user_default_agent_for

        ensure_user_default_agent_for(settings, uid)
    except Exception as e:
        logger.warning(f"[Users] Failed to create default agent for {uid}: {e}")
    return user
