"""The memory view's endpoints: /api/memory.

Lists the Agent's memory files and serves one for the viewer. Editing them
goes through the workspace write route, which knows where system assets live;
deletion only applies to daily memory files (MEMORY.md is protected).
"""

import json

import web

from channel.web.api.workspace import _mark_memory_dirty
from channel.web.core._common import (
    _get_workspace_root,
    _request_agent_id,
    _request_user_id,
    _require_auth,
)
from common.log import logger


def _require_owned_agent(params) -> str:
    """带模拟用户请求时，只允许访问该用户自己的智能体记忆。"""
    uid = _request_user_id()
    agent_id = _request_agent_id(params) or ""
    if uid:
        from agent.user_settings import agent_owned_by_user

        if not agent_owned_by_user(agent_id, uid):
            raise PermissionError("you can only view memory of your own agents")
    return agent_id


class MemoryHandler:
    def GET(self):
        _require_auth()
        web.header('Content-Type', 'application/json; charset=utf-8')
        try:
            from agent.memory.service import MemoryService
            params = web.input(
                page='1', page_size='20', category='memory', agent_id=''
            )
            agent_id = _require_owned_agent(params)
            workspace_root = _get_workspace_root(agent_id=agent_id)
            service = MemoryService(workspace_root)
            # `list_files` clamps both through `page_window`, which is what that
            # helper exists for (and what /api/sessions calls directly). Casting
            # here first defeated it: `?page=` or a stale bookmark raised
            # ValueError inside the handler, and the view showed the Python
            # message instead of the first page.
            result = service.list_files(
                page=params.page, page_size=params.page_size,
                category=params.category,
            )
            return json.dumps({"status": "success", **result}, ensure_ascii=False)
        except PermissionError as e:
            return json.dumps({"status": "error", "message": str(e)})
        except Exception as e:
            logger.error(f"[WebChannel] Memory API error: {e}")
            return json.dumps({"status": "error", "message": str(e)})


class MemoryContentHandler:
    def GET(self):
        _require_auth()
        web.header('Content-Type', 'application/json; charset=utf-8')
        try:
            from agent.memory.service import MemoryService
            params = web.input(filename='', category='memory', agent_id='')
            if not params.filename:
                return json.dumps({"status": "error", "message": "filename required"})
            agent_id = _require_owned_agent(params)
            workspace_root = _get_workspace_root(agent_id=agent_id)
            service = MemoryService(workspace_root)
            result = service.get_content(params.filename, category=params.category)
            return json.dumps({"status": "success", **result}, ensure_ascii=False)
        except ValueError:
            return json.dumps({"status": "error", "message": "invalid filename"})
        except PermissionError as e:
            return json.dumps({"status": "error", "message": str(e)})
        except FileNotFoundError:
            return json.dumps({"status": "error", "message": "file not found"})
        except Exception as e:
            logger.error(f"[WebChannel] Memory content API error: {e}")
            return json.dumps({"status": "error", "message": str(e)})


class MemoryDeleteHandler:
    """Delete one daily memory file; MEMORY.md is never deletable here."""

    def POST(self):
        _require_auth()
        web.header('Content-Type', 'application/json; charset=utf-8')
        try:
            from agent.memory.service import MemoryService
            body = json.loads(web.data() or b"{}")
            filename = (body.get("filename") or "").strip()
            if not filename:
                return json.dumps({"status": "error", "message": "filename required"})
            agent_id = _require_owned_agent(body)
            workspace_root = _get_workspace_root(agent_id=agent_id)
            result = MemoryService(workspace_root).delete_daily(filename)
            # The search index is built from the files on disk; flag it stale
            # so the next search drops the deleted file's chunks.
            _mark_memory_dirty(agent_id)
            logger.info(
                f"[WebChannel] Memory file deleted: {result['filename']} "
                f"(agent={agent_id or 'default'})"
            )
            return json.dumps({"status": "success", **result}, ensure_ascii=False)
        except ValueError as e:
            return json.dumps({"status": "error", "message": str(e)})
        except PermissionError as e:
            return json.dumps({"status": "error", "message": str(e)})
        except FileNotFoundError:
            return json.dumps({"status": "error", "message": "file not found"})
        except Exception as e:
            logger.error(f"[WebChannel] Memory delete API error: {e}")
            return json.dumps({"status": "error", "message": str(e)})
