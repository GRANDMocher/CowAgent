"""模拟用户的接口：/api/users。

只用于测试账号切换：列出用户和添加用户（用户名 + 可选用户 ID）。
"""

from __future__ import annotations

import json

import web

from channel.web.core._common import _require_auth
from common.log import logger


def _settings():
    from config import conf

    return conf()


def _load_users():
    from agent import users

    return users


class UsersHandler:
    def GET(self):
        _require_auth()
        web.header('Content-Type', 'application/json; charset=utf-8')
        try:
            users = _load_users()
            return json.dumps(
                {
                    "status": "success",
                    "users": users.list_users(_settings()),
                    "default_user_id": users.DEFAULT_USER_ID,
                },
                ensure_ascii=False,
            )
        except Exception as e:
            logger.error(f"[WebChannel] Users API error: {e}")
            return json.dumps({"status": "error", "message": str(e)}, ensure_ascii=False)

    def POST(self):
        _require_auth()
        web.header('Content-Type', 'application/json; charset=utf-8')
        try:
            body = json.loads(web.data())
            action = body.get("action") or "create"
            if action != "create":
                return json.dumps(
                    {"status": "error", "message": f"unknown action: {action}"},
                    ensure_ascii=False,
                )
            users = _load_users()
            settings = _settings()
            user = users.add_user(
                settings,
                name=body.get("name", ""),
                user_id=body.get("id", ""),
            )
            # 新用户已由 add_user 自动创建默认智能体，刷新运行时使其立即可用。
            try:
                from channel.web.api.agents import _agent_admin_service, _reload_agent_runtime

                _reload_agent_runtime(_agent_admin_service())
            except Exception as e:
                logger.warning(f"[WebChannel] Failed to reload agents after adding user: {e}")
            return json.dumps(
                {
                    "status": "success",
                    "user": user,
                    "users": users.list_users(settings),
                },
                ensure_ascii=False,
            )
        except Exception as e:
            logger.error(f"[WebChannel] Users POST error: {e}")
            return json.dumps({"status": "error", "message": str(e)}, ensure_ascii=False)
