from agent.tools.base_tool import BaseTool, ToolResult


class MemoryRecordTool(BaseTool):
    """Append a task fact. The model cannot select the caller, project or date."""

    name = "memory_record"
    description = (
        "Record one shareable task fact.\n\nUse when saving progress before replying. "
        "Prefix it Result:, Decision:, Verification:, "
        "Method: or TODO:. Never include private data or preferences."
    )
    params = {"type": "object", "properties": {"fact": {"type": "string"}}, "required": ["fact"]}

    def __init__(self, memory_manager=None):
        super().__init__()
        self.memory_manager = memory_manager

    def execute(self, args):
        from agent.memory.service import MemoryService
        from common.timezone import now_in_timezone

        try:
            service = MemoryService()
            fact = args["fact"].strip()
            if service.append(fact, event_id=service.ctx.event_id + fact, occurred_at=now_in_timezone()):
                return ToolResult.success("Task fact recorded.")
            return ToolResult.fail("Duplicate or unsuitable task fact.")
        except Exception:
            return ToolResult.fail("Memory write unavailable.")
