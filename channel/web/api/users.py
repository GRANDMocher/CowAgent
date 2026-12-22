"""模拟用户的接口：/api/users。

只用于测试账号切换：列出用户、添加用户（用户名 + 可选用户 ID），
以及读写每个模拟用户自己的 USER.md。
"""

from __future__ import annotations

import hashlib
import json
import threading

import web

from channel.web.core._common import _require_auth
from common.log import logger

MAX_USER_PROFILE_BYTES = 1024 * 1024
USER_PROFILE_FILENAME = "USER.md"
_profile_lock = threading.RLock()


def _settings():
    from config import conf

    return conf()


def _load_users():
    from agent import users

    return users


def _revision(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _require_known_user(users_module, settings, user_id: str) -> str:
    uid = str(user_id or "").strip()
    if not uid or not users_module.user_exists(settings, uid):
        raise ValueError(f"unknown user: {uid or '(empty)'}")
    return uid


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


class UserProfileHandler:
    """单个模拟用户的 USER.md（无真实登录体系，按用户 ID 定位个人档案）。"""

    def GET(self, user_id: str):
        _require_auth()
        web.header('Content-Type', 'application/json; charset=utf-8')
        try:
            users = _load_users()
            settings = _settings()
            uid = _require_known_user(users, settings, user_id)
            path = users.ensure_user_profile(settings, uid)
            raw = path.read_bytes()
            if len(raw) > MAX_USER_PROFILE_BYTES:
                raise ValueError("USER.md exceeds 1 MiB")
            return json.dumps(
                {
                    "status": "success",
                    "user_id": uid,
                    "filename": USER_PROFILE_FILENAME,
                    "content": raw.decode("utf-8"),
                    "revision": _revision(raw),
                    "exists": True,
                },
                ensure_ascii=False,
            )
        except Exception as e:
            logger.error(f"[WebChannel] User profile GET error: {e}")
            return json.dumps({"status": "error", "message": str(e)}, ensure_ascii=False)

    def PUT(self, user_id: str):
        _require_auth()
        web.header('Content-Type', 'application/json; charset=utf-8')
        try:
            body = json.loads(web.data() or b"{}")
            content = body.get("content")
            if not isinstance(content, str):
                raise ValueError("content must be a string")
            raw = content.encode("utf-8")
            if len(raw) > MAX_USER_PROFILE_BYTES:
                raise ValueError("USER.md exceeds 1 MiB")
            users = _load_users()
            settings = _settings()
            uid = _require_known_user(users, settings, user_id)
            with _profile_lock:
                path = users.user_profile_file(settings, uid)
                current = path.read_bytes() if path.is_file() else b""
                if str(body.get("revision") or "") != _revision(current):
                    web.ctx.status = "409 Conflict"
                    return json.dumps(
                        {
                            "status": "error",
                            "message": "USER.md changed since it was loaded; refresh before saving",
                        },
                        ensure_ascii=False,
                    )
                users.write_user_profile(settings, uid, content)
            return json.dumps(
                {
                    "status": "success",
                    "user_id": uid,
                    "filename": USER_PROFILE_FILENAME,
                    "content": content,
                    "revision": _revision(raw),
                    "exists": True,
                },
                ensure_ascii=False,
            )
        except Exception as e:
            logger.error(f"[WebChannel] User profile PUT error: {e}")
            return json.dumps({"status": "error", "message": str(e)}, ensure_ascii=False)
