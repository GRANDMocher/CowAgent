# encoding:utf-8
"""模拟用户功能：默认用户、拼音 ID、持久化与智能体/分身归属。"""

import json
import os
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from agent import team, users
from agent.admin import AgentAdminError, AgentAdminService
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


def test_default_user_is_mocher(settings):
    assert users.list_users(settings) == [
        {"id": "HumanUserMocher", "name": "Mocher"}
    ]


@pytest.mark.parametrize("name, expected", [
    ("Mocher", "HumanUserMocher"),
    ("张三", "HumanUserZhangSan"),
    ("李小明", "HumanUserLiXiaoMing"),
])
def test_default_user_id_uses_pinyin_with_capitalized_parts(name, expected):
    assert users.default_user_id_for(name) == expected


def test_add_user_persists_generated_and_explicit_ids(settings):
    created = users.add_user(settings, "张三")
    assert created == {"id": "HumanUserZhangSan", "name": "张三"}

    added = users.add_user(settings, "测试员", user_id="HumanUserTester")
    assert added == {"id": "HumanUserTester", "name": "测试员"}

    path = users.users_file(settings)
    assert path.is_file()
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert {u["id"] for u in saved["users"]} == {
        "HumanUserMocher", "HumanUserZhangSan", "HumanUserTester"
    }
    assert [u["id"] for u in users.list_users(settings)] == [
        "HumanUserMocher", "HumanUserZhangSan", "HumanUserTester"
    ]


def test_add_user_rejects_duplicate_and_invalid_input(settings):
    with pytest.raises(users.UserStoreError):
        users.add_user(settings, "   ")
    with pytest.raises(users.UserStoreError):
        users.add_user(settings, "Mocher")  # 生成的 ID 与默认用户重复
    with pytest.raises(users.UserStoreError):
        users.add_user(settings, "Bad", user_id="bad id!")
    users.add_user(settings, "张三")
    with pytest.raises(users.UserStoreError):
        users.add_user(settings, "张三")


def test_agents_and_avatars_record_owner_user(settings, tmp_path):
    users.add_user(settings, "张三")
    service = AgentAdminService(str(tmp_path / "config.json"), settings=settings)

    plain = service.create_agent("research", "Research")
    assert plain["user_id"] == "HumanUserMocher"

    owned = service.create_agent(
        "twin", "Twin", kind="avatar", user_id="HumanUserZhangSan"
    )
    assert owned["user_id"] == "HumanUserZhangSan"

    snapshot = {a["id"]: a for a in service.snapshot()["agents"]}
    assert snapshot["research"]["user_id"] == "HumanUserMocher"
    assert snapshot["twin"]["user_id"] == "HumanUserZhangSan"

    updated = service.update_agent("twin", description="我的分身")
    assert updated["user_id"] == "HumanUserZhangSan"
    saved = next(item for item in team.read(settings)["agents"] if item["id"] == "twin")
    assert saved["user_id"] == "HumanUserZhangSan"


def test_create_agent_rejects_unknown_user(settings, tmp_path):
    service = AgentAdminService(str(tmp_path / "config.json"), settings=settings)
    with pytest.raises(AgentAdminError):
        service.create_agent("stranger", "Stranger", user_id="HumanUserNobody")


def test_only_owner_can_modify_agent_and_avatar(settings, tmp_path):
    users.add_user(settings, "张三")
    service = AgentAdminService(str(tmp_path / "config.json"), settings=settings)
    service.create_agent("research", "Research", user_id="HumanUserMocher")
    service.create_agent("twin", "Twin", kind="avatar", user_id="HumanUserZhangSan")

    # 自己可以修改自己的智能体与分身。
    updated = service.update_agent(
        "research", description="我的智能体", user_id="HumanUserMocher"
    )
    assert updated["description"] == "我的智能体"

    # 其他人的智能体、分身都不能修改或删除。
    for agent_id, intruder in (
        ("research", "HumanUserZhangSan"),
        ("twin", "HumanUserMocher"),
    ):
        with pytest.raises(AgentAdminError):
            service.update_agent(
                agent_id, description="越权", user_id=intruder
            )
        with pytest.raises(AgentAdminError):
            service.delete_agent(agent_id, user_id=intruder)
    with pytest.raises(AgentAdminError):
        service.set_knowledge_mode("research", "own", user_id="HumanUserZhangSan")
    with pytest.raises(AgentAdminError):
        service.write_core_file(
            "research", "AGENT.md", "x", "", user_id="HumanUserZhangSan"
        )

    # 分身的归属用户本人可以修改。
    own_twin = service.update_agent(
        "twin", description="我的分身", user_id="HumanUserZhangSan"
    )
    assert own_twin["description"] == "我的分身"


def test_users_handler_lists_and_creates(settings):
    import channel.web.api.users as users_api

    with patch.object(users_api, "_require_auth", lambda: None), \
            patch.object(users_api, "_settings", lambda: settings), \
            patch.object(users_api.web, "header", lambda *a, **k: None), \
            patch.object(users_api.web, "data",
                         lambda: json.dumps({"action": "create", "name": "张三"})):
        created = json.loads(users_api.UsersHandler().POST())
        listing = json.loads(users_api.UsersHandler().GET())

    assert created["status"] == "success"
    assert created["user"] == {"id": "HumanUserZhangSan", "name": "张三"}
    assert any(u["id"] == "HumanUserZhangSan" for u in listing["users"])


def test_console_has_user_switcher_and_add_dialog():
    from channel.web.core import template

    html = template.render("chat.html")
    assert 'id="user-switcher"' in html
    assert 'id="user-add-btn"' in html
    assert 'id="user-add-overlay"' in html


def test_web_backend_exposes_users_route():
    from conftest import web_backend_py

    source = web_backend_py()
    assert "'/api/users', 'UsersHandler'" in source
    assert "class UsersHandler:" in source
