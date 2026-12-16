"""部门人员接口：/api/departments。

部门本身只保存名称、归属用户和成员 ID；成员合法性（只能添加当前用户名下
的智能体或分身）在这里对照智能体清单校验。
"""

from __future__ import annotations

import json
import os

import web

from channel.web.core._common import _require_auth
from common.log import logger
from config import get_data_root


def _settings():
    from config import conf

    return conf()


def _load_departments():
    from agent import departments

    return departments


def _agent_owner_map(settings) -> dict:
    """当前智能体/分身的归属用户：agent_id -> user_id。"""
    from agent.admin import AgentAdminService
    from agent.users import DEFAULT_USER_ID

    service = AgentAdminService(
        os.path.join(get_data_root(), "config.json"), settings=settings
    )
    snapshot = service.snapshot()
    return {
        agent["id"]: agent.get("user_id") or DEFAULT_USER_ID
        for agent in snapshot.get("agents", [])
    }


def _require_user(users_module, settings, user_id: str) -> str:
    uid = str(user_id or "").strip()
    if not uid or not users_module.user_exists(settings, uid):
        raise ValueError(f"unknown user: {uid or '(empty)'}")
    return uid


class DepartmentsHandler:
    def GET(self):
        _require_auth()
        web.header('Content-Type', 'application/json; charset=utf-8')
        try:
            store = _load_departments()
            settings = _settings()
            return json.dumps(
                {
                    "status": "success",
                    "departments": store.list_departments(settings),
                },
                ensure_ascii=False,
            )
        except Exception as e:
            logger.error(f"[WebChannel] Departments API error: {e}")
            return json.dumps({"status": "error", "message": str(e)}, ensure_ascii=False)

    def POST(self):
        _require_auth()
        web.header('Content-Type', 'application/json; charset=utf-8')
        try:
            body = json.loads(web.data() or b"{}")
            action = str(body.get("action") or "create")
            settings = _settings()
            store = _load_departments()
            from agent import users as users_store

            user_id = body.get("user_id") or users_store.DEFAULT_USER_ID

            if action == "create":
                uid = _require_user(users_store, settings, user_id)
                dept = store.add_department(
                    settings, name=body.get("name", ""), user_id=uid
                )
            elif action == "add_members":
                uid = _require_user(users_store, settings, user_id)
                dept_id = str(body.get("id") or "").strip()
                raw_ids = body.get("agent_ids")
                if not isinstance(raw_ids, list) or not raw_ids:
                    raise ValueError("at least one member is required")
                owner_map = _agent_owner_map(settings)
                agent_ids = []
                for raw in raw_ids:
                    agent_id = str(raw or "").strip()
                    if agent_id and agent_id not in agent_ids:
                        agent_ids.append(agent_id)
                for agent_id in agent_ids:
                    if agent_id not in owner_map:
                        raise ValueError(f"agent not found: {agent_id}")
                    if owner_map[agent_id] != uid:
                        raise ValueError(f"agent does not belong to this user: {agent_id}")
                dept = store.add_members(
                    settings, dept_id, agent_ids, user_id=uid
                )
            elif action == "remove_member":
                uid = _require_user(users_store, settings, user_id)
                dept = store.remove_member(
                    settings,
                    dept_id=str(body.get("id") or "").strip(),
                    agent_id=str(body.get("agent_id") or "").strip(),
                    user_id=uid,
                )
            elif action == "delete":
                uid = _require_user(users_store, settings, user_id)
                store.delete_department(
                    settings, str(body.get("id") or "").strip(), user_id=uid
                )
                dept = None
            else:
                raise ValueError(f"unknown action: {action}")

            return json.dumps(
                {
                    "status": "success",
                    "department": dept,
                    "departments": store.list_departments(settings),
                },
                ensure_ascii=False,
            )
        except Exception as e:
            logger.error(f"[WebChannel] Departments POST error: {e}")
            return json.dumps({"status": "error", "message": str(e)}, ensure_ascii=False)
