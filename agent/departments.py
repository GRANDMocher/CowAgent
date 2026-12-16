"""部门与人员归属：团队里的部门清单保存在 ``agents/departments.json``。

每个部门归属于一个模拟用户（``user_id``），成员是当前用户名下的智能体或
分身 ID。同一个成员只属于一个部门：把已属于其他部门的人员添加到新部门时，
会从原部门移出，避免一个人同时挂在多个部门下。
"""

from __future__ import annotations

import json
import re
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional

from agent.users import DEFAULT_USER_ID, valid_user_id
from common.atomic_write import write_text_atomic
from common.log import logger

FILE_NAME = "departments.json"
NAME_MAX = 40

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_lock = threading.RLock()


class DepartmentStoreError(ValueError):
    """部门清单操作失败；消息可直接展示给控制台。"""


def departments_file(settings: Mapping[str, Any]) -> Path:
    from agent.team import instance_root

    return instance_root(settings) / "agents" / FILE_NAME


def _normalise_name(value: Any) -> str:
    return " ".join(str(value or "").split())


def _new_id() -> str:
    return "dept-" + uuid.uuid4().hex[:8]


def _clean_department(item: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(item, Mapping):
        return None
    dept_id = str(item.get("id") or "").strip()
    name = _normalise_name(item.get("name"))
    user_id = str(item.get("user_id") or DEFAULT_USER_ID).strip()
    if not _ID_RE.fullmatch(dept_id) or not name or not valid_user_id(user_id):
        return None
    if len(name) > NAME_MAX:
        name = name[:NAME_MAX]
    members: List[str] = []
    raw_members = item.get("members")
    if isinstance(raw_members, list):
        for raw in raw_members:
            agent_id = str(raw or "").strip()
            if agent_id and agent_id not in members:
                members.append(agent_id)
    return {"id": dept_id, "name": name, "user_id": user_id, "members": members}


def _read(settings: Mapping[str, Any]) -> List[Dict[str, Any]]:
    path = departments_file(settings)
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return []
    except OSError as e:
        logger.warning(f"[Departments] Cannot read {path}: {e}")
        return []
    try:
        data = json.loads(raw)
    except ValueError as e:
        logger.error(f"[Departments] {path} is not valid JSON: {e}")
        return []
    items = data.get("departments") if isinstance(data, Mapping) else None
    result: List[Dict[str, Any]] = []
    if isinstance(items, list):
        for item in items:
            dept = _clean_department(item)
            if dept is not None and all(d["id"] != dept["id"] for d in result):
                result.append(dept)
    return result


def _write(settings: Mapping[str, Any], departments: Iterable[Mapping[str, Any]]) -> None:
    path = departments_file(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"departments": [dict(dept) for dept in departments]}
    write_text_atomic(
        path,
        json.dumps(payload, indent=4, ensure_ascii=False) + "\n",
    )


def _copy(dept: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "id": dept["id"],
        "name": dept["name"],
        "user_id": dept["user_id"],
        "members": list(dept.get("members") or []),
    }


def _owned_user_id(user_id: Optional[str]) -> str:
    uid = str(user_id or DEFAULT_USER_ID).strip()
    if not valid_user_id(uid):
        raise DepartmentStoreError(f"invalid user id: {uid!r}")
    return uid


def _find(departments: List[Dict[str, Any]], dept_id: str, user_id: Optional[str]) -> Dict[str, Any]:
    target = str(dept_id or "").strip()
    for dept in departments:
        if dept["id"] != target:
            continue
        if user_id is not None and dept["user_id"] != user_id:
            break
        return dept
    raise DepartmentStoreError(f"department not found: {target}")


def list_departments(settings: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """所有用户的部门（按创建顺序）。"""
    return [_copy(dept) for dept in _read(settings)]


def get_department(
    settings: Mapping[str, Any], dept_id: str, user_id: Optional[str] = None
) -> Dict[str, Any]:
    uid = _owned_user_id(user_id) if user_id is not None else None
    return _copy(_find(_read(settings), dept_id, uid))


def add_department(
    settings: Mapping[str, Any], name: str, user_id: str = DEFAULT_USER_ID
) -> Dict[str, Any]:
    """新建部门；同一用户下部门名称不能重复。"""
    cleaned = _normalise_name(name)
    if not cleaned:
        raise DepartmentStoreError("department name is required")
    if len(cleaned) > NAME_MAX:
        raise DepartmentStoreError(f"department name must be at most {NAME_MAX} characters")
    uid = _owned_user_id(user_id)
    with _lock:
        departments = _read(settings)
        if any(d["user_id"] == uid and d["name"] == cleaned for d in departments):
            raise DepartmentStoreError(f"department already exists: {cleaned}")
        dept_id = _new_id()
        while any(d["id"] == dept_id for d in departments):
            dept_id = _new_id()
        dept = {"id": dept_id, "name": cleaned, "user_id": uid, "members": []}
        departments.append(dept)
        _write(settings, departments)
        return _copy(dept)


def add_members(
    settings: Mapping[str, Any],
    dept_id: str,
    agent_ids: Iterable[str],
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """把成员加入部门；已在其他部门的人会被移入当前部门。"""
    uid = _owned_user_id(user_id) if user_id is not None else None
    incoming: List[str] = []
    for raw in agent_ids or []:
        agent_id = str(raw or "").strip()
        if agent_id and agent_id not in incoming:
            incoming.append(agent_id)
    if not incoming:
        raise DepartmentStoreError("at least one member is required")
    with _lock:
        departments = _read(settings)
        target = _find(departments, dept_id, uid)
        owner_id = target["user_id"]
        for dept in departments:
            if dept is target or dept["user_id"] != owner_id:
                continue
            dept["members"] = [m for m in dept.get("members", []) if m not in incoming]
        members = list(target.get("members") or [])
        for agent_id in incoming:
            if agent_id not in members:
                members.append(agent_id)
        target["members"] = members
        _write(settings, departments)
        return _copy(target)


def remove_member(
    settings: Mapping[str, Any],
    dept_id: str,
    agent_id: str,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """把成员移出部门；成员不在该部门时保持原样。"""
    uid = _owned_user_id(user_id) if user_id is not None else None
    target_member = str(agent_id or "").strip()
    if not target_member:
        raise DepartmentStoreError("member id is required")
    with _lock:
        departments = _read(settings)
        target = _find(departments, dept_id, uid)
        target["members"] = [m for m in target.get("members", []) if m != target_member]
        _write(settings, departments)
        return _copy(target)


def delete_department(
    settings: Mapping[str, Any], dept_id: str, user_id: Optional[str] = None
) -> None:
    """删除部门；只移除部门本身，不会删除人员（智能体/分身）。"""
    uid = _owned_user_id(user_id) if user_id is not None else None
    with _lock:
        departments = _read(settings)
        target = _find(departments, dept_id, uid)
        remaining = [d for d in departments if d["id"] != target["id"]]
        _write(settings, remaining)


def forget_member(settings: Mapping[str, Any], agent_id: str) -> int:
    """智能体被删除后，把它从所有部门成员中移除；返回清理的部门数。"""
    target = str(agent_id or "").strip()
    if not target:
        return 0
    with _lock:
        departments = _read(settings)
        changed = 0
        for dept in departments:
            members = dept.get("members") or []
            if target in members:
                dept["members"] = [m for m in members if m != target]
                changed += 1
        if changed:
            _write(settings, departments)
        return changed
