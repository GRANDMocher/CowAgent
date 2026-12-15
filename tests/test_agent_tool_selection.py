"""Per-Agent built-in tool selection reaching the runtime tool loader."""


def test_load_tools_filters_to_the_agents_selection(tmp_path, monkeypatch):
    from config import conf
    from bridge.agent_initializer import AgentInitializer

    monkeypatch.setitem(conf(), "tools", {})
    initializer = AgentInitializer(bridge=None, agent_bridge=None)
    tools = initializer._load_tools(
        workspace_root=str(tmp_path),
        memory_manager=None,
        memory_tools=[],
        session_id=None,
        tool_selection=["read", "write"],
    )
    names = {t.name for t in tools}
    assert {"read", "write"} <= names
    assert "bash" not in names
    assert "search_files" not in names


def test_load_tools_with_none_selection_loads_all_available(tmp_path, monkeypatch):
    from config import conf
    from bridge.agent_initializer import AgentInitializer

    monkeypatch.setitem(conf(), "tools", {})
    initializer = AgentInitializer(bridge=None, agent_bridge=None)
    tools = initializer._load_tools(
        workspace_root=str(tmp_path),
        memory_manager=None,
        memory_tools=[],
        session_id=None,
        tool_selection=None,
    )
    names = {t.name for t in tools}
    assert {"read", "write", "bash"} <= names
