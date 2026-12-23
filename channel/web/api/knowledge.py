"""The knowledge view's endpoints: /api/knowledge/*.

The document tree, a document's contents, the relation graph, and importing
new documents.
"""

import gzip
import json

import web

from channel.web.core._common import (
    _first_value,
    _multipart_lists,
    _read_uploaded_file_bytes_limited,
    _require_auth,
)
from common import state_dir
from common.log import logger

# A large base lists to megabytes of JSON; compressing shrinks that roughly
# tenfold for a remote console, and small bodies are not worth the CPU.
_GZIP_MIN_BYTES = 64 * 1024


def _json_body(payload):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    env = getattr(web.ctx, "env", None) or {}
    if len(body) >= _GZIP_MIN_BYTES and "gzip" in env.get("HTTP_ACCEPT_ENCODING", ""):
        web.header("Content-Encoding", "gzip")
        web.header("Vary", "Accept-Encoding")
        return gzip.compress(body, compresslevel=1)
    return body


def _knowledge_service(reindex_in_background: bool = False):
    """The single global knowledge base: shared by every Agent and every user."""
    from agent.knowledge.service import KnowledgeService

    return KnowledgeService(
        str(state_dir.shared_root()),
        reindex_in_background=reindex_in_background,
    )


def _history_dir(knowledge_dir) -> str:
    """Where a knowledge base sits in version history, '' if it is not kept there."""
    try:
        from pathlib import Path
        from agent.assets.manifest import is_asset_path

        rel = Path(knowledge_dir).resolve().relative_to(state_dir.shared_root().resolve()).as_posix()
        return rel if is_asset_path(f"{rel}/index.md") else ""
    except Exception:
        return ""


class KnowledgeListHandler:
    def GET(self):
        _require_auth()
        web.header("Content-Type", "application/json; charset=utf-8")
        try:
            svc = _knowledge_service()
            # Pages and folders may have been changed directly by the Agent;
            # refresh the generated index before the console lists the base.
            if svc.has_indexable_content():
                svc.rebuild_index_md()
            return _json_body({"status": "success", **svc.list_tree(), "history_dir": _history_dir(svc.knowledge_dir)})
        except Exception as e:
            logger.error(f"[WebChannel] Knowledge list error: {e}")
            return json.dumps({"status": "error", "message": str(e)})


class KnowledgeReadHandler:
    def GET(self):
        _require_auth()
        web.header("Content-Type", "application/json; charset=utf-8")
        try:
            from pathlib import Path

            params = web.input(path="")
            svc = _knowledge_service()
            result = svc.read_file(params.path)
            # Absolute directory of the doc (posix separators), so clients can
            # resolve image srcs that are relative to the doc into /api/file
            # URLs. Additive field; read_file itself stays untouched.
            rel = str(result["path"]).replace("\\", "/")
            result["dir"] = Path(svc.knowledge_dir, *rel.split("/")).parent.as_posix()
            return json.dumps({"status": "success", **result}, ensure_ascii=False)
        except (ValueError, FileNotFoundError) as e:
            return json.dumps({"status": "error", "message": str(e)})
        except Exception as e:
            logger.error(f"[WebChannel] Knowledge read error: {e}")
            return json.dumps({"status": "error", "message": str(e)})


class KnowledgeGraphHandler:
    def GET(self):
        _require_auth()
        web.header("Content-Type", "application/json; charset=utf-8")
        try:
            return _json_body(_knowledge_service().build_graph())
        except Exception as e:
            logger.error(f"[WebChannel] Knowledge graph error: {e}")
            return json.dumps({"nodes": [], "links": []})


class KnowledgeActionHandler:
    def POST(self):
        _require_auth()
        web.header("Content-Type", "application/json; charset=utf-8")
        try:
            body = json.loads(web.data() or b"{}")
            action = body.get("action", "")
            payload = body.get("payload") or {}
            # Answer once the files are written; the reindex - a full scan,
            # possibly an embedding call, possibly a wait on the index the
            # Agent is using - runs behind the response.
            result = _knowledge_service(reindex_in_background=True).dispatch(action, payload)
            return json.dumps(
                {
                    "status": "success" if result["code"] < 300 else "error",
                    **result,
                },
                ensure_ascii=False,
            )
        except Exception as e:
            logger.error(f"[WebChannel] Knowledge action error: {e}")
            return json.dumps({"status": "error", "code": 500, "message": str(e), "payload": None})


class KnowledgeImportHandler:
    def POST(self):
        _require_auth()
        web.header("Content-Type", "application/json; charset=utf-8")
        try:
            from agent.knowledge.service import KnowledgeService

            content_length = int(getattr(web.ctx, "env", {}).get("CONTENT_LENGTH") or 0)
            if content_length > KnowledgeService.MAX_IMPORT_TOTAL_SIZE:
                return json.dumps(
                    {
                        "status": "error",
                        "code": 413,
                        "message": "import batch too large",
                        "payload": None,
                    }
                )
            params = _multipart_lists(KnowledgeService.MAX_IMPORT_FILES * 2 + 16)
            target_category = _first_value(params, "target_category", "")
            conflict_strategy = _first_value(params, "conflict_strategy", "skip")
            uploaded = list(params.get("files") or []) + list(params.get("file") or [])
            if not uploaded:
                return json.dumps({"status": "error", "code": 400, "message": "No files uploaded", "payload": None})
            if len(uploaded) > KnowledgeService.MAX_IMPORT_FILES:
                return json.dumps(
                    {
                        "status": "error",
                        "code": 400,
                        "message": f"too many files: max {KnowledgeService.MAX_IMPORT_FILES}",
                        "payload": None,
                    }
                )

            files = []
            total_size = 0
            for file_obj in uploaded:
                if file_obj is None:
                    continue
                filename = getattr(file_obj, "filename", "") or getattr(file_obj, "name", "")
                content = _read_uploaded_file_bytes_limited(file_obj, KnowledgeService.MAX_IMPORT_FILE_SIZE)
                total_size += len(content)
                if total_size > KnowledgeService.MAX_IMPORT_TOTAL_SIZE:
                    return json.dumps(
                        {
                            "status": "error",
                            "code": 413,
                            "message": "import batch too large",
                            "payload": None,
                        }
                    )
                files.append(
                    {
                        "filename": filename,
                        "content": content,
                    }
                )

            result = _knowledge_service(reindex_in_background=True).dispatch(
                "import_documents",
                {
                    "target_category": target_category,
                    "conflict_strategy": conflict_strategy,
                    "files": files,
                },
            )
            return json.dumps(
                {
                    "status": "success" if result["code"] < 300 else "error",
                    **result,
                },
                ensure_ascii=False,
            )
        except Exception as e:
            logger.error(f"[WebChannel] Knowledge import error: {e}", exc_info=True)
            return json.dumps({"status": "error", "code": 500, "message": str(e), "payload": None})
