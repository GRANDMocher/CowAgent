"""按模拟用户隔离的个人管理设置（配置 / 记忆 / 集成）。

模拟用户只在控制台浏览器本地切换，但个人管理中的设置需要真正跟着用户走：
每个用户拥有独立的个人配置文件（覆盖在全局默认值之上），记忆只允许访问
自己名下的智能体，集成（渠道 / 网页分享 / Chat API）也按用户隔离。

默认用户 Mocher 继续使用全局 ``config.json``，保持既有安装行为不变；
其他模拟用户的覆盖保存在 ``<instance_root>/users/<user_id>/config.json``。
"""

from __future__ import annotations

import copy
import functools
import json
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

from agent.users import DEFAULT_USER_ID, normalise_user_id, user_data_dir
from common.log import logger
from config import base_conf, read_config_template, scoped_conf

_active = threading.local()

# 这些是实例基础设施字段，不随模拟用户变化。
_SYSTEM_KEYS = {
    "agent_workspace",
    "appdata_dir",
    "timezone",
    "web_host",
    "web_port",
    "web_password",
    "web_session_expire_days",
    "web_file_serve_root",
    "proxy",
}

# 各渠道的凭据/端口字段：新用户默认是干净的，不继承默认用户的机器人配置。
_CHANNEL_KEYS = (
    "feishu_app_id",
    "feishu_app_secret",
    "feishu_token",
    "feishu_bot_name",
    "feishu_event_mode",
    "dingtalk_client_id",
    "dingtalk_client_secret",
    "dingtalk_robot_code",
    "wecom_bot_id",
    "wecom_bot_secret",
    "wecom_bot_token",
    "wecom_bot_encoding_aes_key",
    "wecom_bot_mode",
    "weixin_token",
    "weixin_base_url",
    "qq_app_id",
    "qq_app_secret",
    "wechatcom_corp_id",
    "wechatcomapp_agent_id",
    "wechatcomapp_secret",
    "wechatcomapp_token",
    "wechatcomapp_aes_key",
    "wechatcomapp_port",
    "wechat_kf_corp_id",
    "wechat_kf_secret",
    "wechat_kf_token",
    "wechat_kf_aes_key",
    "wechat_kf_port",
    "wechatmp_app_id",
    "wechatmp_app_secret",
    "wechatmp_token",
    "wechatmp_aes_key",
    "wechatmp_port",
    "telegram_token",
    "slack_bot_token",
    "slack_app_token",
    "discord_token",
)


def user_settings_dir(settings: Mapping[str, Any], user_id: str) -> Path:
    """某个模拟用户的个人数据目录：``<instance_root>/users/<user_id>``。"""
    return user_data_dir(settings, user_id)


def user_config_file(settings: Mapping[str, Any], user_id: str) -> Path:
    return user_settings_dir(settings, user_id) / "config.json"


def load_user_overlay(settings: Mapping[str, Any], user_id: str) -> Dict[str, Any]:
    """读取用户自己的配置覆盖层；没有或损坏时返回空字典。"""
    path = user_config_file(settings, user_id)
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError) as e:
        logger.warning(f"[UserSettings] Cannot read {path}: {e}")
        return {}
    try:
        data = json.loads(raw)
    except ValueError as e:
        logger.warning(f"[UserSettings] {path} is not valid JSON: {e}")
        return {}
    return data if isinstance(data, dict) else {}


def _effective_config(base: Mapping[str, Any], overlay: Mapping[str, Any]) -> Dict[str, Any]:
    """实例基础设施字段取全局值，其余个人字段从模板默认值起并叠加用户覆盖。"""
    effective: Dict[str, Any] = {key: copy.deepcopy(base.get(key)) for key in _SYSTEM_KEYS if key in base}
    template = read_config_template()
    for key, value in template.items():
        if key in _SYSTEM_KEYS:
            continue
        effective[key] = copy.deepcopy(value)

    # 厂商密钥/地址恢复默认（未配置状态）。
    try:
        from channel.web.core.providers import PROVIDER_MODELS

        for pinfo in PROVIDER_MODELS.values():
            key_field = pinfo.get("api_key_field")
            if key_field:
                effective[key_field] = ""
            base_key = pinfo.get("api_base_key")
            if base_key:
                effective[base_key] = pinfo.get("api_base_default") or ""
    except Exception as e:  # pragma: no cover - 防御式
        logger.debug(f"[UserSettings] Provider defaults unavailable: {e}")

    for key in _CHANNEL_KEYS:
        effective.pop(key, None)
    effective["channel_type"] = "web"
    effective["external_api_enabled"] = False
    effective["external_api_token"] = ""
    effective["custom_providers"] = []
    effective["bot_type"] = ""
    effective["reasoning_effort_by_model"] = {}
    effective.pop("web_public_url", None)

    # Ignore stale instance settings left in a personal file by earlier versions.
    effective.update({key: copy.deepcopy(value) for key, value in overlay.items() if key not in _SYSTEM_KEYS})
    return effective


def active_user_id() -> str:
    """当前线程正在服务的模拟用户 ID；未设置时回退到默认用户。"""
    return getattr(_active, "user_id", None) or DEFAULT_USER_ID


def active_user_is_explicit() -> bool:
    """当前请求是否显式携带了模拟用户（来自前端的用户切换）。"""
    return bool(getattr(_active, "explicit", False))


def is_personal_user(user_id: Optional[str] = None) -> bool:
    return normalise_user_id(user_id if user_id is not None else active_user_id()) != DEFAULT_USER_ID


@contextmanager
def user_settings_scope(user_id: Optional[str] = None):
    """为当前请求套用某个模拟用户的个人配置。

    默认用户不覆盖配置（沿用全局 config.json）；非默认用户使用其覆盖文件。
    """
    prev = (getattr(_active, "user_id", None), getattr(_active, "explicit", False))
    raw = str(user_id or "").strip()
    uid = normalise_user_id(raw)
    explicit = bool(raw)
    _active.user_id = uid
    _active.explicit = explicit
    try:
        if uid == DEFAULT_USER_ID:
            # A nested default-user request must also reset the write destination.
            with scoped_conf():
                yield uid
            return
        settings = base_conf()
        path = user_config_file(settings, uid)
        overlay = load_user_overlay(settings, uid)
        effective = _effective_config(settings, overlay)
        with scoped_conf(effective, str(path)):
            yield uid
    finally:
        _active.user_id, _active.explicit = prev


def personal_scope(fn):
    """给 web handler 方法套上个人配置作用域的装饰器。"""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        from channel.web.core._common import _request_user_id

        with user_settings_scope(_request_user_id()):
            return fn(*args, **kwargs)

    return wrapper


def owner_of_agent(agent_id: str) -> str:
    """智能体归属的模拟用户；找不到时回退到默认用户。"""
    try:
        from agent.registry import get_agent_registry

        registry = get_agent_registry()
        target = agent_id or registry.default_agent_id
        profile = registry.get(target, require_enabled=False)
        return (profile.user_id or DEFAULT_USER_ID) if profile else DEFAULT_USER_ID
    except Exception:
        return DEFAULT_USER_ID


def agent_owned_by_user(agent_id: str, user_id: Optional[str]) -> bool:
    uid = str(user_id or "").strip()
    if not uid:
        return True
    return owner_of_agent(agent_id) == normalise_user_id(uid)
