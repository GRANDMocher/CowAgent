# encoding:utf-8
"""团队-部门人员：部门持久化、成员归属、接口与侧边栏入口。"""

import json
import os
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from agent import departments, team, users
from agent.admin import AgentAdminService
from agent.registry import AgentRegistry, set_agent_registry


def _pin(settings):
    set_agent_registry(AgentRegistry.from_config(team.resolve(settings)))


@pytest.fixture
def settings(tmp_path):
    data = {"agent_workspace": str(tmp_path)}
    _pin(data)
    try:
        yield data
    finally:
        set_agent_registry(None)


def _service(tmp_path, settings):
    return AgentAdminService(str(tmp_path / "config.json"), settings=settings)


def test_create_and_list_departments(settings):
    created = departments.add_department(settings, "研发部", "HumanUserMocher")
    assert created["name"] == "研发部"
    assert created["user_id"] == "HumanUserMocher"
    assert created["members"] == []
    assert created["id"].startswith("dept-")

    other = departments.add_department(settings, "研发部", "HumanUserZhangSan")
    assert other["id"] != created["id"]

    path = departments.departments_file(settings)
    assert path.is_file()
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert len(saved["departments"]) == 2
    assert [d["name"] for d in departments.list_departments(settings)] == ["研发部", "研发部"]


def test_department_validation(settings):
    with pytest.raises(departments.DepartmentStoreError):
        departments.add_department(settings, "   ", "HumanUserMocher")
    with pytest.raises(departments.DepartmentStoreError):
        departments.add_department(settings, "x" * 41, "HumanUserMocher")
    with pytest.raises(departments.DepartmentStoreError):
        departments.add_department(settings, "研发部", "bad user!")
    departments.add_department(settings, "研发部", "HumanUserMocher")
    with pytest.raises(departments.DepartmentStoreError):
        departments.add_department(settings, " 研发部 ", "HumanUserMocher")


def test_member_add_move_remove_and_delete(settings):
    a = departments.add_department(settings, "研发部", "HumanUserMocher")
    b = departments.add_department(settings, "产品部", "HumanUserMocher")

    departments.add_members(settings, a["id"], ["agent-a", "agent-b"], "HumanUserMocher")
    # 已属于研发部的人加入产品部时会从原部门移出，保证只有一个归属部门。
    departments.add_members(settings, b["id"], ["agent-a"], "HumanUserMocher")
    listed = {d["id"]: d for d in departments.list_departments(settings)}
    assert listed[a["id"]]["members"] == ["agent-b"]
    assert listed[b["id"]]["members"] == ["agent-a"]

    departments.add_members(settings, b["id"], ["agent-a", "agent-c"], "HumanUserMocher")
    listed = {d["id"]: d for d in departments.list_departments(settings)}
    assert listed[b["id"]]["members"] == ["agent-a", "agent-c"]

    departments.remove_member(settings, b["id"], "agent-a", "HumanUserMocher")
    assert departments.get_department(settings, b["id"], "HumanUserMocher")["members"] == ["agent-c"]

    departments.delete_department(settings, a["id"], "HumanUserMocher")
    assert [d["id"] for d in departments.list_departments(settings)] == [b["id"]]
    with pytest.raises(departments.DepartmentStoreError):
        departments.delete_department(settings, a["id"], "HumanUserMocher")


def test_departments_are_scoped_to_owner(settings):
    dept = departments.add_department(settings, "研发部", "HumanUserMocher")
    with pytest.raises(departments.DepartmentStoreError):
        departments.add_members(settings, dept["id"], ["agent-a"], "HumanUserZhangSan")
    with pytest.raises(departments.DepartmentStoreError):
        departments.delete_department(settings, dept["id"], "HumanUserZhangSan")


def test_forget_member_removes_agent_from_every_department(settings):
    a = departments.add_department(settings, "研发部", "HumanUserMocher")
    b = departments.add_department(settings, "产品部", "HumanUserMocher")
    departments.add_members(settings, a["id"], ["agent-a"], "HumanUserMocher")
    departments.add_members(settings, b["id"], ["agent-b"], "HumanUserMocher")
    # 手工构造一个跨部门脏数据，确认清理会遍历所有部门。
    saved = json.loads(departments.departments_file(settings).read_text(encoding="utf-8"))
    saved["departments"][1]["members"].append("agent-a")
    departments.departments_file(settings).write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")

    assert departments.forget_member(settings, "agent-a") == 2
    listed = {d["id"]: d["members"] for d in departments.list_departments(settings)}
    assert listed[a["id"]] == []
    assert listed[b["id"]] == ["agent-b"]
    assert departments.forget_member(settings, "agent-a") == 0


def test_deleting_agent_clears_department_membership(settings, tmp_path):
    service = _service(tmp_path, settings)
    service.create_agent("research", "Research", user_id="HumanUserMocher")
    dept = departments.add_department(settings, "研发部", "HumanUserMocher")
    departments.add_members(settings, dept["id"], ["research"], "HumanUserMocher")

    service.delete_agent("research")
    assert departments.get_department(settings, dept["id"], "HumanUserMocher")["members"] == []


def _post(payload, settings):
    import channel.web.api.departments as departments_api

    with patch.object(departments_api, "_require_auth", lambda: None), \
            patch.object(departments_api, "_settings", lambda: settings), \
            patch.object(departments_api.web, "header", lambda *a, **k: None), \
            patch.object(departments_api.web, "data",
                         lambda: json.dumps(payload)):
        return json.loads(departments_api.DepartmentsHandler().POST())


def _get(settings):
    import channel.web.api.departments as departments_api

    with patch.object(departments_api, "_require_auth", lambda: None), \
            patch.object(departments_api, "_settings", lambda: settings), \
            patch.object(departments_api.web, "header", lambda *a, **k: None):
        return json.loads(departments_api.DepartmentsHandler().GET())


def test_departments_handler_validates_agent_ownership(settings, tmp_path):
    users.add_user(settings, "张三")
    service = _service(tmp_path, settings)
    service.create_agent("research", "Research", user_id="HumanUserMocher")
    service.create_agent("twin", "Twin", kind="avatar", user_id="HumanUserZhangSan")

    created = _post({"action": "create", "name": "研发部", "user_id": "HumanUserMocher"}, settings)
    assert created["status"] == "success"
    dept_id = created["department"]["id"]

    added = _post({
        "action": "add_members", "id": dept_id,
        "agent_ids": ["research"], "user_id": "HumanUserMocher",
    }, settings)
    assert added["status"] == "success"
    assert added["department"]["members"] == ["research"]

    # 别人的智能体不能加进当前用户的部门，也不能跨用户操作部门。
    wrong_owner = _post({
        "action": "add_members", "id": dept_id,
        "agent_ids": ["twin"], "user_id": "HumanUserMocher",
    }, settings)
    assert wrong_owner["status"] == "error"
    wrong_dept = _post({
        "action": "add_members", "id": dept_id,
        "agent_ids": ["twin"], "user_id": "HumanUserZhangSan",
    }, settings)
    assert wrong_dept["status"] == "error"

    zhang_dept = _post({"action": "create", "name": "分身组", "user_id": "HumanUserZhangSan"}, settings)
    zhang_id = zhang_dept["department"]["id"]
    added_twin = _post({
        "action": "add_members", "id": zhang_id,
        "agent_ids": ["twin"], "user_id": "HumanUserZhangSan",
    }, settings)
    assert added_twin["status"] == "success"
    assert added_twin["department"]["members"] == ["twin"]

    listing = _get(settings)
    assert listing["status"] == "success"
    assert {d["id"] for d in listing["departments"]} == {dept_id, zhang_id}

    removed = _post({
        "action": "remove_member", "id": zhang_id,
        "agent_id": "twin", "user_id": "HumanUserZhangSan",
    }, settings)
    assert removed["department"]["members"] == []

    deleted = _post({"action": "delete", "id": dept_id, "user_id": "HumanUserMocher"}, settings)
    assert deleted["status"] == "success"
    assert [d["id"] for d in deleted["departments"]] == [zhang_id]


def test_departments_handler_rejects_unknown_user_and_action(settings):
    bad_user = _post({"action": "create", "name": "研发部", "user_id": "HumanUserNobody"}, settings)
    assert bad_user["status"] == "error"
    bad_action = _post({"action": "rename", "name": "研发部", "user_id": "HumanUserMocher"}, settings)
    assert bad_action["status"] == "error"


def test_sidebar_has_team_group_and_agents_moved_out_of_manage():
    from channel.web.core import template

    html = template.render("chat.html")
    team_start = html.index('data-group="team"')
    chat_start = html.index('data-group="chat"')
    assert team_start < chat_start
    team_html = html[team_start:chat_start]
    assert 'data-view="departments"' in team_html
    assert 'data-view="agents"' in team_html

    manage_start = html.index('data-group="manage"')
    manage_end = html.index('data-group="monitor"')
    assert 'data-view="agents"' not in html[manage_start:manage_end]
    assert 'data-view="config"' in html[manage_start:manage_end]

    assert 'id="view-departments"' in html
    assert 'id="department-create-btn"' in html
    assert 'id="departments-list"' in html
    assert '/assets/css/departments.css' in html
    assert '/assets/js/views/departments.js' in html


def test_web_backend_exposes_departments_route_and_team_path():
    from conftest import web_backend_py

    source = web_backend_py()
    assert "'/api/departments', 'DepartmentsHandler'" in source
    assert "class DepartmentsHandler:" in source
    assert "team|artifacts" in source
