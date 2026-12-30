"""Team chat hand-offs and compatibility helpers for incoming peer requests."""

from __future__ import annotations

import hashlib
import threading
from dataclasses import dataclass
from typing import Mapping, Optional, Tuple

from agent.tools.base_tool import BaseTool, ToolResult
from bridge.context import Context
from bridge.reply import ReplyType
from common.log import logger

# Marks delegated runs so they can be told apart from turns a user started.
TASK_SOURCE = "delegation"


def delegated_prompt(source_name: str, source_id: str, task: str) -> str:
    """What the teammate is actually asked. Shared with the path that serves
    a hand-off arriving from another process, so both read identically."""
    return (
        f"Delegated by Agent '{source_name}' ({source_id}).\n\n"
        f"Task:\n{task}\n\n"
        "Return a concise result to the delegating Agent. Do not address the user directly."
    )


def delegated_result_text(reply) -> str:
    """The teammate's answer as text for the delegating Agent.

    A teammate that sent files comes back as a file reply whose ``content``
    is the first file's URL; its prose rides in ``text_content``. Returning
    ``content`` alone would hand back a bare link and drop the answer.
    """
    if reply is None:
        return ""
    if reply.type not in (ReplyType.IMAGE_URL, ReplyType.FILE):
        return reply.content or ""
    parts = [getattr(reply, "text_content", "") or ""]
    for r in [reply] + list(getattr(reply, "extra_replies", None) or []):
        url = str(r.content or "")
        if not url:
            continue
        # Only a published image renders inline; a local path stays as it was.
        is_web = url.lower().startswith(("http://", "https://"))
        parts.append(f"![]({url})" if r.type == ReplyType.IMAGE_URL and is_web else url)
    return "\n\n".join(p for p in parts if p)


def format_delegate_result(
    source_name: str,
    target_name: str,
    content: str,
    status: str = "done",
    duration_seconds: float = 0,
) -> str:
    """Display an acknowledgement or a legacy inline delegation result."""
    from agent.tools.subagent.subagent import _format_duration

    heading = f"{source_name} → {target_name}"
    if status == "handed_off":
        return f"**{heading}**"
    if duration_seconds:
        heading += f" · {_format_duration(duration_seconds)}"
    body = content or "(no output)"
    if status != "done":
        body = f"**{status}** — {body}"
    return f"### {heading}\n\n{body}"


@dataclass(frozen=True)
class DelegationPolicy:
    enabled: bool = True
    allowed_targets: Optional[Mapping[str, Tuple[str, ...]]] = None
    max_depth: int = 3
    timeout_seconds: float = 600.0
    max_message_chars: int = 8000

    @classmethod
    def from_config(cls, raw) -> "DelegationPolicy":
        if raw is False:
            return cls(enabled=False)
        if raw is None or raw is True:
            raw = {}
        if not isinstance(raw, Mapping):
            raise ValueError("agent_delegation must be an object or boolean")

        allow = raw.get("allowed_targets")
        normalized = None
        if allow is not None:
            if not isinstance(allow, Mapping):
                raise ValueError("allowed_targets must map source Agent IDs to lists")
            normalized = {}
            for source, targets in allow.items():
                if not isinstance(source, str) or not isinstance(targets, (list, tuple)):
                    raise ValueError("allowed_targets entries must contain lists")
                if not all(isinstance(target, str) for target in targets):
                    raise ValueError("allowed target IDs must be strings")
                normalized[source] = tuple(targets)

        max_depth = int(raw.get("max_depth", 3))
        timeout_seconds = float(raw.get("timeout_seconds", 600))
        max_message_chars = int(raw.get("max_message_chars", 8000))
        if not 1 <= max_depth <= 8:
            raise ValueError("max_depth must be between 1 and 8")
        if not 0.01 <= timeout_seconds <= 3600:
            raise ValueError("timeout_seconds must be between 0.01 and 3600")
        if not 1 <= max_message_chars <= 100000:
            raise ValueError("max_message_chars must be between 1 and 100000")
        return cls(
            enabled=bool(raw.get("enabled", True)),
            allowed_targets=normalized,
            max_depth=max_depth,
            timeout_seconds=timeout_seconds,
            max_message_chars=max_message_chars,
        )

    def allows(self, source_agent_id: str, target_agent_id: str) -> bool:
        if not self.enabled:
            return False
        if self.allowed_targets is None:
            return source_agent_id != target_agent_id
        targets = self.allowed_targets.get(source_agent_id, ())
        return "*" in targets or target_agent_id in targets


# One delegated target answers one turn at a time within a conversation, so
# concurrent hands-offs to the same relay session queue behind this lock rather
# than interleaving in the target's transcript.
_relay_locks = {}
_relay_locks_guard = threading.Lock()


def _relay_lock(session_id: str) -> threading.Lock:
    with _relay_locks_guard:
        return _relay_locks.setdefault(session_id, threading.Lock())


class AgentDelegateTool(BaseTool):
    """Transfer the floor. Only the conversation driver may start the next speaker."""

    name = "agent_delegate"
    description = (
        "Hand the current turn to one teammate in this shared conversation.\n\n"
        "Use when a listed teammate should take over the conversation. Include your findings and "
        "the next task. Make this your last call because success ends your run immediately. "
        "The teammate can hand the turn back. Use subagent for private research you will summarize."
    )

    params = {
        "type": "object",
        "properties": {
            "agent_id": {
                "type": "string",
                "description": ("The teammate's Agent ID (the @id shown for them in the team conversation section)."),
            },
            "task": {
                "type": "string",
                "description": ("What to do next, including any relevant findings or file paths."),
            },
        },
        "required": ["agent_id", "task"],
    }

    def __init__(self, config: dict = None):
        self.config = config or {}
        self.agent_bridge = None
        self.current_context = None
        self.turn = None

    def _policy(self) -> DelegationPolicy:
        if self.config:
            return DelegationPolicy.from_config(self.config)
        from config import conf

        return DelegationPolicy.from_config(conf().get("agent_delegation", {}))

    @staticmethod
    def _session_id(source_agent_id: str, target_agent_id: str, root_session_id: str) -> str:
        digest = hashlib.sha256(root_session_id.encode("utf-8")).hexdigest()[:16]
        return f"delegate_{source_agent_id}_{target_agent_id}_{digest}"

    def _team_members(self, context_values: dict, source_agent_id: str) -> list:
        """Allow only other members of this conversation, including its owner."""
        # Older incoming peers supply their roster directly.
        members = context_values.get("delegation_members")
        host_id = None
        if not members:
            session_id = str(context_values.get("delegation_root_session") or context_values.get("session_id") or "")
            if not session_id:
                return []
            # The conversation owner (host). On a user-facing turn routing has
            # overwritten ``agent_id`` with the host, so it names the owner even
            # when a guest is the one speaking. Members are stored under the
            # host, so read them with the host id, not the speaking source.
            host_id = context_values.get("agent_id") or source_agent_id
            try:
                from agent.workspace import session_prefs

                members = session_prefs.get_prefs(session_id, host_id).get("members")
            except Exception as exc:
                logger.warning(f"[AgentDelegate] Could not read team members: {exc}")
                return []

        policy = self._policy_safe()
        roster = []
        candidate_ids = list(members or [])
        if host_id and host_id not in candidate_ids:
            candidate_ids.insert(0, host_id)
        for member_id in candidate_ids:
            if not member_id or member_id == source_agent_id:
                continue
            if policy is not None and not policy.allows(source_agent_id, member_id):
                continue
            # A teammate may be hosted in another process; the roster lists it
            # the same way, and the hand-off itself picks the route later.
            from agent.multiagent import resolve_teammate

            entry = resolve_teammate(member_id, self.agent_bridge.agent_registry)
            if entry is None:
                continue
            if any(item["id"] == entry["id"] for item in roster):
                continue
            roster.append({"id": entry["id"], "name": entry["name"]})
        return roster

    def _policy_safe(self) -> Optional[DelegationPolicy]:
        try:
            return self._policy()
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _roster_hint(roster: list) -> str:
        """One-line "who you can actually delegate to" for an error message."""
        if not roster:
            return "There are no teammates you can delegate to in this conversation."
        names = ", ".join(f"{item['name']} ({item['id']})" for item in roster)
        return f"Teammates you can delegate to: {names}."

    def execute(self, params: dict) -> ToolResult:
        if self.agent_bridge is None or self.current_context is None:
            return ToolResult.fail("Agent delegation is not attached to this turn")

        try:
            policy = self._policy()
        except (TypeError, ValueError) as exc:
            return ToolResult.fail(f"Invalid delegation policy: {exc}")
        if not policy.enabled:
            return ToolResult.fail("Agent delegation is disabled")
        context_values = dict(self.current_context.kwargs)
        # The context's agent_id is the owner, even while a guest speaks.
        source_agent_id = context_values.get("speaker_agent_id") or context_values.get("agent_id")
        if not source_agent_id:
            return ToolResult.fail("Source Agent could not be resolved")
        try:
            source = self.agent_bridge.agent_registry.get(source_agent_id)
        except (KeyError, ValueError):
            return ToolResult.fail(f"Source Agent '{source_agent_id}' is not available")

        roster = self._team_members(context_values, source.id)
        return self._delegate(params, policy, source, roster)

    def _delegate(
        self,
        params: dict,
        policy: DelegationPolicy,
        source,
        roster: list,
    ) -> ToolResult:
        # The roster shows ids as "@id", so a model often passes the "@" too.
        # Strip it rather than reject a correct target on a cosmetic prefix.
        target_agent_id = (params.get("agent_id") or "").strip().lstrip("@")
        task = (params.get("task") or "").strip()
        if not target_agent_id or not task:
            return ToolResult.fail("agent_id and task are required for delegation")
        if len(task) > policy.max_message_chars:
            return ToolResult.fail(f"Delegated task exceeds {policy.max_message_chars} characters")
        # The target must be a teammate in this conversation, not just any Agent
        # the ACL would allow: delegation stays inside the team the user set up.
        # Name the real options so the model can correct itself in one step
        # rather than guessing again.
        target = next((item for item in roster if item["id"] == target_agent_id), None)
        if target is None:
            return ToolResult.fail(
                f"'{target_agent_id}' is not a teammate you can delegate to in this "
                f"conversation. {self._roster_hint(roster)}"
            )
        if self.turn is None:
            return ToolResult.fail("This run cannot hand off the conversation.")
        error = self.turn.request(source.id, target_agent_id, task, policy)
        if error:
            return ToolResult.fail(error)
        return ToolResult.success(
            {
                "status": "handed_off",
                "delegated_by": source.id,
                "agent_id": target_agent_id,
                "agent_name": target["name"],
                "depth": self.turn.depth + 1,
            },
            display=f"**{source.name} → {target['name']}**",
        )


def attach_agent_delegate_to_tool(tool, agent_bridge, context: Context, turn=None) -> None:
    """Bind the current source turn and bridge to a delegation tool instance."""

    tool.agent_bridge = agent_bridge
    tool.current_context = context
    tool.turn = turn
