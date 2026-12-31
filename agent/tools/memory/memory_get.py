"""
Memory get tool

Allows agents to read specific sections from memory files
"""

from agent.tools.base_tool import BaseTool
from agent.tools.utils.truncate import split_lines
from agent.tools.utils.credentials import is_credential_path


class MemoryGetTool(BaseTool):
    """Tool for reading memory file contents"""

    name: str = "memory_get"
    description = "Read project memory by file_id.\n\nUse when verifying an earlier result before replying."
    params = {
        "type": "object",
        "properties": {
            "file_id": {"type": "string"},
            "project_id": {"type": "string"},
            "include_archived": {"type": "boolean"},
            "path": {"type": "string", "description": "knowledge/... only"},
            "start_line": {
                "type": "integer",
                "description": "Starting line number (optional, default: 1)",
                "default": 1,
            },
            "num_lines": {
                "type": "integer",
                "description": "Number of lines to read (optional, reads all if not specified)",
            },
        },
    }

    def __init__(self, memory_manager=None):
        """Allow metadata discovery without opening an Agent's memory."""
        super().__init__()
        self.memory_manager = memory_manager
        from config import conf

        if conf().get("knowledge", True):
            self.description += " Provide a path only for knowledge pages."

    def execute(self, args: dict):
        """
        Execute memory file read

        Args:
            args: Dictionary with path, start_line, num_lines

        Returns:
            ToolResult with file content
        """
        from agent.tools.base_tool import ToolResult

        from agent.memory.service import MemoryService
        from common.state_dir import knowledge_dir
        from config import conf

        start_line = args.get("start_line", 1)
        num_lines = args.get("num_lines")
        try:
            if num_lines is not None and num_lines <= 0:
                return ToolResult.fail("Invalid line count")
            path = args.get("file_id") or args.get("path", "")
            if args.get("file_id"):
                content = MemoryService().get_content(
                    path, args.get("project_id"), args.get("include_archived") is True
                )["content"]
            elif path.startswith("knowledge/") and conf().get("knowledge", True):
                root = knowledge_dir().resolve()
                file_path = (root / path[len("knowledge/") :]).resolve()
                file_path.relative_to(root)
                if file_path.suffix.lower() != ".md" or is_credential_path(str(file_path)):
                    return ToolResult.fail("Access denied")
                content = file_path.read_text(encoding="utf-8-sig")
            else:
                return ToolResult.fail("A valid memory file_id is required")
            lines = split_lines(content)

            # Handle line range
            if start_line < 1:
                start_line = 1

            start_idx = start_line - 1

            if num_lines:
                end_idx = start_idx + num_lines
                selected_lines = lines[start_idx:end_idx]
            else:
                selected_lines = lines[start_idx:]

            result = "\n".join(selected_lines)

            # Add metadata
            total_lines = len(lines)
            shown_lines = len(selected_lines)
            if shown_lines:
                line_span = f"{start_line}-{start_line + shown_lines - 1}"
            else:
                line_span = "none"

            output = [f"File: {path}", f"Lines: {line_span} (total: {total_lines})", "", result]

            return ToolResult.success("\n".join(output))

        except Exception:
            return ToolResult.fail("Memory unavailable")
