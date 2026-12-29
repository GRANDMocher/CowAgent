"""Agents whose turns run on an external engine.

An Agent in the team roster may carry an ``engine``: a program that speaks
the Agent Client Protocol (ACP) over stdio, such as Claude Code or Codex
through their ACP adapters, Gemini CLI, OpenCode, or a command of your own.
Such an Agent is listed, addressed and talked to like any other, but its
turns are answered by that program instead of CowAgent's own runtime.

The program is started on this machine, signs in with its own account, and
asks before it edits files or runs commands; those requests are answered by
the session's permission mode, and the process runs under the OS sandbox
when that is on. Connectivity checks stop before opening a session.
"""

from __future__ import annotations

import threading
from dataclasses import replace
from typing import Optional

from common.log import logger

TRANSPORT_NAME = "external_agents"
SDK_PROVIDER = "sdk"
CODEX_PRESET = "codex"

_transport = None
_lock = threading.Lock()


def ensure_installed():
    """The transport that runs external-engine Agents, installed on first use."""
    global _transport
    with _lock:
        if _transport is None:
            from agent.external.transport import ExternalAgentTransport
            from agent.multiagent import add_transport

            _transport = ExternalAgentTransport()
            add_transport(TRANSPORT_NAME, _transport)
        return _transport


def install() -> bool:
    """Make the roster's external-engine Agents reachable; True when there are any.

    Nothing is installed for a roster without them, so a deployment that
    never uses an external engine routes exactly as before. Creating one
    later installs the transport on its first turn.
    """
    from agent.external.spec import registry_specs

    specs = registry_specs()
    if not specs:
        return False
    ensure_installed()
    logger.info(f"[ExternalAgent] agents on an external engine: {', '.join(specs)}")
    return True


def codex_tool_mode():
    from config import base_conf

    return "cowagent" if base_conf().get("codex_tool_mode") == "cowagent" else "native"


def uses_cowagent_tools(profile):
    engine = getattr(profile, "engine", None) or {}
    return engine.get("preset") == CODEX_PRESET and codex_tool_mode() == "cowagent"


def native_owner(profile, session_id):
    """Only native engines own the whole turn. Isolated Codex runs inside the local agent."""
    selected = owner_engine(profile, session_id)
    return None if uses_cowagent_tools(selected) else selected


def retire_codex_sessions():
    """Switch tool hosts from the persisted transcript, never an out-of-date runtime."""
    from bridge.bridge import Bridge

    bridge = Bridge()._agent_bridge
    local = []
    if bridge:
        for agent_id, sid, agent in bridge.iter_agent_instances(include_defaults=False):
            if getattr(agent.model, "_codex_profile", None) is not None:
                if bridge._runtime_is_busy(agent_id, sid, agent):
                    return False
                local.append((agent_id, sid))
    transport = _transport
    if transport:
        sessions = [s for s in transport.pool.sessions() if s.spec.preset == CODEX_PRESET]
        if any(s.busy for s in sessions):
            return False
        for session in sessions:
            transport.pool.discard(session.spec.id, session.root, forget=False)
    for agent_id, sid in local:
        bridge.clear_session(sid, agent_id)
    return True


def peer_for(profile):
    """The peer that runs ``profile``'s turns, or None for a built-in Agent."""
    if not getattr(profile, "is_external", False) or uses_cowagent_tools(profile):
        return None
    from agent.multiagent import PeerAgent

    ensure_installed()
    return PeerAgent(id=profile.id, name=profile.name or profile.id, description=profile.description or "")


def owner_engine(profile, session_id: str, prefs=None):
    """Resolve one owner's route without registering it as a peer in other chats."""
    if prefs is None:
        from agent.workspace import session_prefs

        prefs = session_prefs.get_prefs(session_id, profile.id)
    if not prefs.get("members") and prefs.get("model"):
        if prefs.get("provider") != SDK_PROVIDER:
            return None
        if prefs["model"] != CODEX_PRESET:
            raise ValueError("Unsupported SDK")
        if (profile.engine or {}).get("preset") != CODEX_PRESET:
            # A session pin carries no command, credentials or workspace of its own.
            engine = {"protocol": "acp", "preset": CODEX_PRESET, "own_memory": True}
            return replace(profile, engine=engine)
    return profile if profile.is_external else None


def invoke_owner(profile, request, on_event=None):
    """Use the resolved profile for this turn only, bypassing peer discovery."""
    from agent.external.spec import spec_from_profile

    spec = spec_from_profile(profile)
    if not spec or not profile.enabled or spec.id != request.target_id:
        raise ValueError("Unavailable SDK agent")
    if spec.preset == CODEX_PRESET:
        from agent.permission import FULL_ACCESS, READ_ONLY, normalize_mode

        # Only the owner follows the conversation directly. Keep the cached
        # profile and its ceiling intact for delegated work and other chats.
        permission = normalize_mode(request.permission_mode, READ_ONLY)
        modes = {**spec.modes, FULL_ACCESS: ["agent-full-access", "full-access"]}
        spec = replace(spec, permission_mode=permission, mode="", modes=modes)
    return ensure_installed().invoke(request, on_event=on_event, spec=spec)


def external_profile(agent_id: Optional[str]):
    """The roster profile for ``agent_id`` when it runs on an external engine."""
    if not agent_id:
        return None
    try:
        from agent.registry import get_agent_registry

        profile = get_agent_registry().get_addressed(agent_id, require_enabled=False)
    except Exception:
        return None
    return profile if profile.is_external else None


def session_mode(session_id: str, owner_id: str) -> str:
    """The permission mode a conversation runs under, for a turn it hands over."""
    try:
        from agent.permission import global_mode, normalize_mode
        from agent.workspace import session_prefs

        mode = session_prefs.get_prefs(session_id, owner_id or None).get("permission")
        return normalize_mode(mode, global_mode()) if mode else global_mode()
    except Exception as e:
        logger.debug(f"[ExternalAgent] session mode unavailable: {e}")
        return ""


def end_session(agent_id: str, session_id: str) -> None:
    """Stop ``agent_id``'s engine session for one conversation, e.g. on /clear."""
    with _lock:
        transport = _transport
    if transport is not None and agent_id:
        transport.pool.discard(agent_id, session_id)
    elif agent_id and session_id:
        from agent.external import resume

        resume.forget(agent_id, session_id)


def flush_daily() -> None:
    """The nightly memory pass for every Agent on an external engine."""
    from agent.external import assets
    from agent.external.spec import registry_specs

    specs = registry_specs()
    with _lock:
        transport = _transport
    sessions = transport.pool.sessions() if transport is not None else []
    roots = {assets.memory_root(spec) for spec in specs.values()}
    roots.update(assets.memory_root(s.spec) for s in sessions)
    assets.daily(sessions, roots)


def reset(agent_id: str) -> None:
    """Stop every running session of ``agent_id``, e.g. after its engine changed."""
    with _lock:
        transport = _transport
    if transport is not None:
        transport.pool.discard_agent(agent_id)
    elif agent_id:
        from agent.external import resume

        resume.forget(agent_id)
