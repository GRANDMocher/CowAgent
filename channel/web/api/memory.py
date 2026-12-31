"""Project memory endpoints. File IDs resolve only inside the authorized catalog."""

import json

import web

from agent.memory.migrate_legacy import MigrationRequired
from agent.memory.service import MemoryService, capture
from channel.web.core._common import _require_auth
from common.log import logger


def _request(operation):
    _require_auth()
    web.header("Content-Type", "application/json; charset=utf-8")
    web.header("Cache-Control", "no-store")
    try:
        params = web.input(
            agent_id="",
            project_id="",
            file_id="",
            include_archived="0",
            page="1",
            page_size="20",
            memory_type="",
            agent_uid="",
        )
        # The console uses simulated accounts. Never accept a user from URL or JSON.
        user = web.ctx.env.get("HTTP_X_COW_USER_ID")
        service = MemoryService(capture(user, params.agent_id or None, source="browser"))
        archived = params.include_archived == "1"
        if operation == "delete":
            body = json.loads(web.data())
            service.delete_daily(body["file_id"], body["project_id"])
            result = {}
        elif operation == "read":
            item = service.get_content(params.file_id, params.project_id, archived)
            result = {"content": item["content"], "file_id": params.file_id, "project_status": item["status"]}
        else:
            files = service.files(all_projects=True, include_archived=archived)
            groups = {}
            for item in files:
                group = groups.setdefault(
                    item["project_id"],
                    {k: item[k] for k in ("project_id", "project_name", "kind", "status", "participants")},
                )
                counts = group.setdefault("counts", {"long_term": 0, "detail": 0})
                counts[item["memory_type"]] += 1
            pid = params.project_id if params.project_id in groups else next(iter(groups), "")
            files = [
                item
                for item in files
                if item["project_id"] == pid
                and (not params.memory_type or item["memory_type"] == params.memory_type)
                and (not params.agent_uid or (item["agent"] or {}).get("agent_uid") == params.agent_uid)
            ]
            size = max(1, min(100, int(params.page_size)))
            start = max(0, int(params.page) - 1) * size
            result = {
                "projects": list(groups.values()),
                "project_id": pid,
                "files": files[start : start + size],
                "total": len(files),
            }
        return json.dumps({"status": "success", **result}, ensure_ascii=False)
    except MigrationRequired:
        web.ctx.status = "503 Service Unavailable"
        return json.dumps({"status": "error", "code": "migration_required"})
    except Exception as exc:
        logger.warning("[Memory] Web request denied (%s)", type(exc).__name__)
        web.ctx.status = "403 Forbidden"
        return json.dumps({"status": "error", "message": "Memory unavailable"})


class MemoryHandler:
    def GET(self):
        return _request("list")


class MemoryContentHandler:
    def GET(self):
        return _request("read")


class MemoryDeleteHandler:
    def POST(self):
        return _request("delete")
