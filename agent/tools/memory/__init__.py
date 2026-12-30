"""
Memory tools for Agent

Provides memory_search and memory_get tools
"""

from agent.tools.memory.memory_search import MemorySearchTool
from agent.tools.memory.memory_get import MemoryGetTool

# Discovery needs only the names. Executable instances belong to one Agent.
MEMORY_TOOLS = {cls.name: cls for cls in (MemorySearchTool, MemoryGetTool)}

__all__ = ["MemorySearchTool", "MemoryGetTool", "MEMORY_TOOLS"]
