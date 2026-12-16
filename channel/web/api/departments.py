"""部门人员接口：/api/departments。

部门清单全局共享：任何已选定的模拟用户都能看到完整名单并维护部门。
成员是模拟用户 ID；成员合法性在这里对照用户清单校验。
"""

from __future__ import annotations

import json

import web

from channel.web.core._common import _require_auth
from common.log import logger


def _settings():
    from config import conf

    return conf()


def _load_departments():
    from agent import departments

    return departments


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

            # 当前操作者必须是一个存在的模拟用户（仅用于确认操作上下文，
            # 部门本身对所有用户共享，不再按创建者隔离）。
            uid = _require_user(users_store, settings, user_id)

            if action == "create":
                dept = store.add_department(
                    settings, name=body.get("name", ""), user_id=uid
                )
            elif action == "add_members":
                dept_id = str(body.get("id") or "").strip()
                raw_ids = body.get("member_ids")
                if not isinstance(raw_ids, list) or not raw_ids:
                    raise ValueError("at least one member is required")
                member_ids = []
                for raw in raw_ids:
                    member_id = _require_user(users_store, settings, str(raw or ""))
                    if member_id not in member_ids:
                        member_ids.append(member_id)
                dept = store.add_members(settings, dept_id, member_ids)
            elif action == "remove_member":
                dept = store.remove_member(
                    settings,
                    dept_id=str(body.get("id") or "").strip(),
                    member_id=str(body.get("member_id") or "").strip(),
                )
            elif action == "delete":
                store.delete_department(settings, str(body.get("id") or "").strip())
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
