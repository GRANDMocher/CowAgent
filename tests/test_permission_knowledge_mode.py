# encoding:utf-8
"""知识库权限独立于工作区权限：可写 / 只读 / 不可访问。"""

import pytest

from agent.permission.policy import (
    FULL_ACCESS,
    KNOWLEDGE_NONE,
    KNOWLEDGE_READ_ONLY,
    KNOWLEDGE_WRITE,
    READ_ONLY,
    WORKSPACE_WRITE,
    check_tool_call,
    check_write_path,
    normalize_knowledge_mode,
)


@pytest.fixture
def dirs(tmp_path):
    workspace = tmp_path / "workspace"
    knowledge = tmp_path / "shared" / "knowledge"
    workspace.mkdir()
    knowledge.mkdir(parents=True)
    page = knowledge / "concepts" / "test.md"
    page.parent.mkdir()
    page.write_text("# test", encoding="utf-8")
    return workspace, knowledge, knowledge / "concepts" / "new.md"


def _check(workspace, knowledge, mode, tool, args, knowledge_mode):
    return check_tool_call(
        mode,
        tool,
        args,
        cwd=str(workspace),
        write_roots=[str(workspace)],
        knowledge_mode=knowledge_mode,
        knowledge_roots=[str(knowledge)],
    )


def test_workspace_read_only_still_allows_knowledge_write(dirs):
    workspace, knowledge, target = dirs
    assert _check(workspace, knowledge, READ_ONLY, "write",
                  {"path": str(target)}, KNOWLEDGE_WRITE).allowed
    assert _check(workspace, knowledge, READ_ONLY, "edit",
                  {"path": str(knowledge / "concepts" / "test.md")}, KNOWLEDGE_WRITE).allowed
    # 工作区自身仍然只读。
    assert not _check(workspace, knowledge, READ_ONLY, "write",
                      {"path": "outside.txt"}, KNOWLEDGE_WRITE).allowed


def test_knowledge_read_only_blocks_writes_but_allows_reads(dirs):
    workspace, knowledge, target = dirs
    assert not _check(workspace, knowledge, WORKSPACE_WRITE, "write",
                      {"path": str(target)}, KNOWLEDGE_READ_ONLY).allowed
    assert _check(workspace, knowledge, READ_ONLY, "read",
                  {"path": str(knowledge / "concepts" / "test.md")},
                  KNOWLEDGE_READ_ONLY).allowed


def test_knowledge_none_blocks_reads_writes_even_in_full_access(dirs):
    workspace, knowledge, target = dirs
    for mode in (READ_ONLY, WORKSPACE_WRITE, FULL_ACCESS):
        assert not _check(workspace, knowledge, mode, "write",
                          {"path": str(target)}, KNOWLEDGE_NONE).allowed
        assert not _check(workspace, knowledge, mode, "read",
                          {"path": str(knowledge / "concepts" / "test.md")},
                          KNOWLEDGE_NONE).allowed
        assert not _check(workspace, knowledge, mode, "memory_get",
                          {"path": "knowledge/concepts/test.md"},
                          KNOWLEDGE_NONE).allowed
    # 非知识库路径在 full-access 下仍然不受知识库权限影响。
    assert _check(workspace, knowledge, FULL_ACCESS, "write",
                  {"path": "other.txt"}, KNOWLEDGE_NONE).allowed


def test_check_write_path_respects_knowledge_permission(dirs):
    workspace, knowledge, target = dirs
    assert check_write_path(
        READ_ONLY, str(target), str(workspace), [str(workspace)],
        knowledge_mode=KNOWLEDGE_WRITE, knowledge_roots=[str(knowledge)],
    ).allowed
    assert not check_write_path(
        WORKSPACE_WRITE, str(target), str(workspace), [str(workspace)],
        knowledge_mode=KNOWLEDGE_READ_ONLY, knowledge_roots=[str(knowledge)],
    ).allowed
    assert not check_write_path(
        FULL_ACCESS, str(target), str(workspace), [str(workspace)],
        knowledge_mode=KNOWLEDGE_NONE, knowledge_roots=[str(knowledge)],
    ).allowed


def test_normalize_knowledge_mode_defaults_and_aliases():
    assert normalize_knowledge_mode(None) == KNOWLEDGE_WRITE
    assert normalize_knowledge_mode("readonly") == KNOWLEDGE_READ_ONLY
    assert normalize_knowledge_mode("none") == KNOWLEDGE_NONE
    assert normalize_knowledge_mode("write") == KNOWLEDGE_WRITE
    assert normalize_knowledge_mode("bogus") == KNOWLEDGE_WRITE


def test_session_prefs_stores_knowledge_permission(tmp_path, monkeypatch):
    from agent.workspace import session_prefs
    from agent.permission import DEFAULT_KNOWLEDGE_MODE

    monkeypatch.setattr(session_prefs, "_store_file", lambda: str(tmp_path / "prefs.json"))
    assert session_prefs.resolve_knowledge_permission("s1", "a1") == DEFAULT_KNOWLEDGE_MODE
    session_prefs.set_prefs("s1", "a1", knowledge_permission=KNOWLEDGE_READ_ONLY)
    assert session_prefs.get_prefs("s1", "a1").get("knowledge_permission") == KNOWLEDGE_READ_ONLY
    assert session_prefs.resolve_knowledge_permission("s1", "a1") == KNOWLEDGE_READ_ONLY
    session_prefs.set_prefs("s1", "a1", knowledge_permission=None)
    assert session_prefs.resolve_knowledge_permission("s1", "a1") == DEFAULT_KNOWLEDGE_MODE
