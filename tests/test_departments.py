# encoding:utf-8
"""团队-部门人员：部门持久化、成员归属、接口与侧边栏入口。"""

import json
import os
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from agent import departments, users


@pytest.fixture
def settings(tmp_path):
    return {"agent_workspace": str(tmp_path)}


def test_create_and_list_departments(settings):
    users.add_user(settings, "张三")
    created = departments.add_department(settings, "研发部", "HumanUserMocher")
    assert created["name"] == "研发部"
    assert created["user_id"] == "HumanUserMocher"
    assert created["members"] == []
    assert created["id"].startswith("dept-")

    other = departments.add_department(settings, "产品部", "HumanUserZhangSan")
    assert other["id"] != created["id"]

    path = departments.departments_file(settings)
    assert path.is_file()
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert len(saved["departments"]) == 2
    # 部门清单全局共享：任何用户都能看到全部部门。
    assert [d["name"] for d in departments.list_departments(settings)] == ["研发部", "产品部"]


def test_department_validation(settings):
    with pytest.raises(departments.DepartmentStoreError):
        departments.add_department(settings, "   ", "HumanUserMocher")
    with pytest.raises(departments.DepartmentStoreError):
        departments.add_department(settings, "x" * 41, "HumanUserMocher")
    with pytest.raises(departments.DepartmentStoreError):
        departments.add_department(settings, "研发部", "bad user!")
    departments.add_department(settings, "研发部", "HumanUserMocher")
    # 部门名称在整个团队内唯一，不区分创建者。
    with pytest.raises(departments.DepartmentStoreError):
        departments.add_department(settings, " 研发部 ", "HumanUserZhangSan")


def test_member_add_move_remove_and_delete(settings):
    a = departments.add_department(settings, "研发部", "HumanUserMocher")
    b = departments.add_department(settings, "产品部", "HumanUserMocher")

    departments.add_members(settings, a["id"], ["HumanUserMocher", "HumanUserZhangSan"])
    # 已属于研发部的人加入产品部时会从原部门移出，保证只有一个归属部门。
    departments.add_members(settings, b["id"], ["HumanUserMocher"])
    listed = {d["id"]: d for d in departments.list_departments(settings)}
    assert listed[a["id"]]["members"] == ["HumanUserZhangSan"]
    assert listed[b["id"]]["members"] == ["HumanUserMocher"]

    departments.add_members(
        settings, b["id"], ["HumanUserMocher", "HumanUserLiSi"]
    )
    listed = {d["id"]: d for d in departments.list_departments(settings)}
    assert listed[b["id"]]["members"] == ["HumanUserMocher", "HumanUserLiSi"]

    departments.remove_member(settings, b["id"], "HumanUserMocher")
    assert departments.get_department(settings, b["id"])["members"] == ["HumanUserLiSi"]

    departments.delete_department(settings, a["id"])
    assert [d["id"] for d in departments.list_departments(settings)] == [b["id"]]
    with pytest.raises(departments.DepartmentStoreError):
        departments.delete_department(settings, a["id"])
    with pytest.raises(departments.DepartmentStoreError):
        departments.add_members(settings, b["id"], ["bad member!"])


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


def test_departments_handler_manages_user_members(settings):
    users.add_user(settings, "张三")

    created = _post({"action": "create", "name": "研发部", "user_id": "HumanUserMocher"}, settings)
    assert created["status"] == "success"
    dept_id = created["department"]["id"]

    added = _post({
        "action": "add_members", "id": dept_id,
        "member_ids": ["HumanUserMocher", "HumanUserZhangSan"],
        "user_id": "HumanUserMocher",
    }, settings)
    assert added["status"] == "success"
    assert added["department"]["members"] == ["HumanUserMocher", "HumanUserZhangSan"]

    # 成员必须是已存在的模拟用户。
    unknown_member = _post({
        "action": "add_members", "id": dept_id,
        "member_ids": ["HumanUserNobody"], "user_id": "HumanUserMocher",
    }, settings)
    assert unknown_member["status"] == "error"

    # 换一个用户登录也能看到并维护同一个部门。
    other_dept = _post({"action": "create", "name": "产品部", "user_id": "HumanUserZhangSan"}, settings)
    other_id = other_dept["department"]["id"]
    moved = _post({
        "action": "add_members", "id": other_id,
        "member_ids": ["HumanUserZhangSan"], "user_id": "HumanUserMocher",
    }, settings)
    assert moved["status"] == "success"
    assert moved["department"]["members"] == ["HumanUserZhangSan"]

    listing = _get(settings)
    assert listing["status"] == "success"
    assert {d["id"] for d in listing["departments"]} == {dept_id, other_id}
    assert {d["id"]: d["members"] for d in listing["departments"]}[dept_id] == ["HumanUserMocher"]

    removed = _post({
        "action": "remove_member", "id": other_id,
        "member_id": "HumanUserZhangSan", "user_id": "HumanUserMocher",
    }, settings)
    assert removed["department"]["members"] == []

    deleted = _post({"action": "delete", "id": dept_id, "user_id": "HumanUserZhangSan"}, settings)
    assert deleted["status"] == "success"
    assert [d["id"] for d in deleted["departments"]] == [other_id]


def test_departments_handler_rejects_unknown_user_and_action(settings):
    bad_user = _post({"action": "create", "name": "研发部", "user_id": "HumanUserNobody"}, settings)
    assert bad_user["status"] == "error"
    bad_action = _post({"action": "rename", "name": "研发部", "user_id": "HumanUserMocher"}, settings)
    assert bad_action["status"] == "error"


def test_sidebar_splits_personal_and_team_management_groups():
    from channel.web.core import template

    html = template.render("chat.html")
    # 项目分组容纳对话与任务；团队分组只保留部门人员与智能体。
    team_start = html.index('data-group="team"')
    project_start = html.index('data-group="project"')
    assert team_start < project_start
    team_html = html[team_start:project_start]
    assert 'data-view="departments"' in team_html
    assert 'data-view="agents"' in team_html
    assert 'data-view="chat"' not in team_html
    assert 'data-group="chat"' not in html

    personal_start = html.index('data-group="personal_manage"')
    project_html = html[project_start:personal_start]
    assert 'data-view="chat"' in project_html
    assert 'data-view="tasks"' in project_html
    assert 'data-view="tasks"' not in team_html

    team_manage_start = html.index('data-group="team_manage"')
    monitor_start = html.index('data-group="monitor"')
    personal_html = html[personal_start:team_manage_start]
    team_manage_html = html[team_manage_start:monitor_start]
    assert 'data-view="config"' in personal_html
    assert 'data-view="memory"' in personal_html
    assert 'data-view="channels"' in personal_html
    assert 'data-view="skills"' not in personal_html
    assert 'data-view="knowledge"' not in personal_html
    assert 'data-view="skills"' in team_manage_html
    assert 'data-view="knowledge"' in team_manage_html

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
