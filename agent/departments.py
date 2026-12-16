"""部门与人员归属：团队里的部门清单保存在 ``agents/departments.json``。

部门清单是全局共享的：所有模拟用户都能看到完整名单并参与维护。成员是
模拟用户 ID（如 ``HumanUserMocher``），而不是智能体或分身。同一个成员只
属于一个部门：把已属于其他部门的人添加到新部门时，会从原部门移出，避免
一个人同时挂在多个部门下。``user_id`` 记录创建者，仅用于追溯。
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
            member_id = str(raw or "").strip()
            if valid_user_id(member_id) and member_id not in members:
                members.append(member_id)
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


def _find(departments: List[Dict[str, Any]], dept_id: str) -> Dict[str, Any]:
    target = str(dept_id or "").strip()
    for dept in departments:
        if dept["id"] == target:
            return dept
    raise DepartmentStoreError(f"department not found: {target}")


def list_departments(settings: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """所有部门（按创建顺序，对所有模拟用户共享）。"""
    return [_copy(dept) for dept in _read(settings)]


def get_department(settings: Mapping[str, Any], dept_id: str) -> Dict[str, Any]:
    return _copy(_find(_read(settings), dept_id))


def add_department(
    settings: Mapping[str, Any], name: str, user_id: str = DEFAULT_USER_ID
) -> Dict[str, Any]:
    """新建部门；部门名称在整个团队内不能重复。"""
    cleaned = _normalise_name(name)
    if not cleaned:
        raise DepartmentStoreError("department name is required")
    if len(cleaned) > NAME_MAX:
        raise DepartmentStoreError(f"department name must be at most {NAME_MAX} characters")
    uid = _owned_user_id(user_id)
    with _lock:
        departments = _read(settings)
        if any(d["name"] == cleaned for d in departments):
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
    member_ids: Iterable[str],
) -> Dict[str, Any]:
    """把人员（模拟用户）加入部门；已在其他部门的人会被移入当前部门。"""
    incoming: List[str] = []
    for raw in member_ids or []:
        member_id = str(raw or "").strip()
        if not valid_user_id(member_id):
            raise DepartmentStoreError(f"invalid member id: {member_id!r}")
        if member_id not in incoming:
            incoming.append(member_id)
    if not incoming:
        raise DepartmentStoreError("at least one member is required")
    with _lock:
        departments = _read(settings)
        target = _find(departments, dept_id)
        for dept in departments:
            if dept is target:
                continue
            dept["members"] = [m for m in dept.get("members", []) if m not in incoming]
        members = list(target.get("members") or [])
        for member_id in incoming:
            if member_id not in members:
                members.append(member_id)
        target["members"] = members
        _write(settings, departments)
        return _copy(target)


def remove_member(settings: Mapping[str, Any], dept_id: str, member_id: str) -> Dict[str, Any]:
    """把人员移出部门；人员不在该部门时保持原样。"""
    target_member = str(member_id or "").strip()
    if not target_member:
        raise DepartmentStoreError("member id is required")
    with _lock:
        departments = _read(settings)
        target = _find(departments, dept_id)
        target["members"] = [m for m in target.get("members", []) if m != target_member]
        _write(settings, departments)
        return _copy(target)


def delete_department(settings: Mapping[str, Any], dept_id: str) -> None:
    """删除部门；只移除部门本身，不会删除成员。"""
    with _lock:
        departments = _read(settings)
        target = _find(departments, dept_id)
        remaining = [d for d in departments if d["id"] != target["id"]]
        _write(settings, remaining)
