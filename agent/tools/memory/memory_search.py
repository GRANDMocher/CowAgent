"""
Memory search tool

Allows agents to search their memory using semantic and keyword search
"""

from datetime import date
from typing import Optional
from agent.tools.base_tool import BaseTool


class MemorySearchTool(BaseTool):
    """Tool for searching agent memory"""

    name: str = "memory_search"
    _USAGE = (
        "\n\nUse when checking task history before replying. Search current project by default. "
        "Cross-project results contain methods only. "
        "For details specify project_id and memory_type=detail. Archives require include_archived."
    )
    description: str = "Find relevant passages in long-term memory by meaning or keyword." + _USAGE
    params: dict = {
        "type": "object",
        "properties": {
            "project_id": {"type": "string"},
            "agent_uid": {"type": "string"},
            "memory_type": {"type": "string", "enum": ["detail", "long_term"]},
            "include_archived": {"type": "boolean"},
            "cross_project": {"type": "boolean"},
            "query": {"type": "string", "description": "Search query (can be natural language question or keywords)"},
            "max_results": {
                "type": "integer",
                "description": "Maximum number of results to return (default: 10)",
                "default": 10,
            },
            "min_score": {
                "type": "number",
                "description": "Minimum relevance score (0-1, default: 0.1)",
                "default": 0.1,
            },
            "date_from": {
                "type": "string",
                "description": "Optional start date for daily notes, inclusive (YYYY-MM-DD).",
            },
            "date_to": {
                "type": "string",
                "description": "Optional, YYYY-MM-DD. Only search daily memory files on or before this date",
            },
        },
        "required": ["query"],
    }

    def __init__(self, memory_manager=None, user_id: Optional[str] = None):
        """Allow metadata discovery without opening an Agent's memory."""
        super().__init__()
        self.memory_manager = memory_manager
        self.user_id = user_id

        from config import conf

        if conf().get("knowledge", True):
            self.description = "Search long-term memory and the knowledge base by meaning or keyword." + self._USAGE

    def execute(self, args: dict):
        """
        Execute memory search

        Args:
            args: Dictionary with query, max_results, min_score

        Returns:
            ToolResult with formatted search results
        """
        from agent.tools.base_tool import ToolResult
        import asyncio

        query = args.get("query")
        max_results = args.get("max_results", 10)
        min_score = args.get("min_score", 0.1)

        if not query:
            return ToolResult.fail("Error: query parameter is required")

        try:
            date_from = self._parse_date(args.get("date_from"))
            date_to = self._parse_date(args.get("date_to"))
        except ValueError as e:
            return ToolResult.fail(f"Error: {e}")
        if date_from and date_to and date_from > date_to:
            date_from, date_to = date_to, date_from

        try:
            results = asyncio.run(
                self.memory_manager.search(
                    query=query,
                    user_id=self.user_id,
                    max_results=max_results,
                    min_score=min_score,
                    knowledge=self._knowledge_search_allowed(),
                    project_id=args.get("project_id"),
                    agent_uid=args.get("agent_uid"),
                    memory_type=args.get("memory_type"),
                    include_archived=args.get("include_archived") is True,
                    cross_project=args.get("cross_project") is True,
                    date_from=date_from,
                    date_to=date_to,
                )
            )

            if not results:
                # Return clear message that no memories exist yet
                # This prevents infinite retry loops
                return ToolResult.success(
                    f"No memories found for '{query}'. "
                    "This is normal if no memories have been stored yet. "
                    "If permitted, save new lasting facts before replying. Do not store secrets."
                )

            # Format results
            output = [f"Found {len(results)} relevant memories:\n"]

            # The knowledge section of the prompt names this root too, but it is
            # skipped entirely when there is no index.md, and these paths are
            # useless to a reader who does not know what they are relative to.
            hint = self._knowledge_root_hint(results)
            if hint:
                output.append(hint)

            for i, result in enumerate(results, 1):
                output.append(f"\n{i}. {result.path} (lines {result.start_line}-{result.end_line})")
                if result.provenance:
                    import json

                    output.append(json.dumps(result.provenance, ensure_ascii=False))
                output.append(f"   Score: {result.score:.3f}")
                output.append(f"   Snippet: {result.snippet}")

            return ToolResult.success("\n".join(output))

        except Exception:
            return ToolResult.fail("Memory search unavailable")

    @staticmethod
    def _parse_date(value) -> Optional[date]:
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        try:
            return date.fromisoformat(str(value).strip()[:10])
        except ValueError:
            raise ValueError(f"invalid date '{value}', expected YYYY-MM-DD") from None

    def _knowledge_search_allowed(self) -> bool:
        """当前会话是否允许检索知识库（知识库不可访问时返回 False）。"""
        agent = getattr(self, "context", None)
        fn = getattr(agent, "effective_knowledge_mode", None)
        if callable(fn):
            try:
                from agent.permission import KNOWLEDGE_NONE

                return fn() != KNOWLEDGE_NONE
            except Exception:
                pass
        return True

    def _knowledge_root_hint(self, results) -> Optional[str]:
        """Where the "knowledge/..." paths below actually live, when that is not
        under the workspace every other tool resolves against.

        An Agent with no knowledge/ of its own reads the shared copy, so these
        paths are relative to the shared root. Said once for the whole result
        set rather than per hit, and only when the two roots differ, so the
        common single-Agent install sees nothing new.
        """
        if not any(str(r.path).startswith("knowledge/") for r in results):
            return None
        try:
            import os
            from common import state_dir

            workspace = str(self.memory_manager.config.get_workspace())
            root = str(state_dir.knowledge_dir(base=workspace))
            own = os.path.join(workspace, "knowledge")
            if os.path.realpath(root) == os.path.realpath(own):
                return None
            return f'("knowledge/..." below is relative to {root})\n'
        except Exception:
            return None
