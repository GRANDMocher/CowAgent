"""
Memory tools for Agent

Provides memory_search and memory_get tools
"""

from agent.tools.memory.memory_search import MemorySearchTool
from agent.tools.memory.memory_get import MemoryGetTool

from agent.tools.memory.memory_record import MemoryRecordTool

# Discovery needs only the names. Executable instances belong to one Agent.
MEMORY_TOOLS = {cls.name: cls for cls in (MemorySearchTool, MemoryGetTool, MemoryRecordTool)}

__all__ = ["MemorySearchTool", "MemoryGetTool", "MemoryRecordTool", "MEMORY_TOOLS"]
