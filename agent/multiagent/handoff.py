"""One user request, one active speaker at a time, one host responsible for closing."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Optional

from agent.protocol import get_cancel_registry
from common.i18n import t
from config import conf


class _SpeakerDeadline:
    """A teammate's time budget must never set the user's stop token."""

    def __init__(self, stop, seconds):
        self.stop = stop
        self.deadline = time.monotonic() + seconds

    def is_set(self):
        return self.stop.is_set() or time.monotonic() >= self.deadline

    def wait(self, timeout=None):
        remaining = max(0, self.deadline - time.monotonic())
        self.stop.wait(remaining if timeout is None else min(remaining, timeout))
        return self.is_set()

    def set(self):
        self.stop.set()


@dataclass
class TeamTurn:
    """Request-local state shared by the Web/IM bridge and streaming chat service."""

    owner: str = ""
    speaker: str = ""
    depth: int = 0
    reviewing: bool = False
    pending: Optional[tuple] = None
    timeout: float = 0
    cancel_key: Optional[str] = None
    stop: Optional[threading.Event] = None
    history: Optional[list] = None
    deadline: Optional[_SpeakerDeadline] = None

    def register(self, key, session_key):
        # Keep cancellation live across the gap between two agent runs.
        if key and not self.cancel_key:
            self.cancel_key = key
            self.stop = get_cancel_registry().register(key, session_id=session_key)
        return self.stop

    def speaker_stop(self):
        if self.timeout and self.stop is not None and self.speaker != self.owner:
            self.deadline = _SpeakerDeadline(self.stop, self.timeout)
            return self.deadline
        return self.stop

    def close(self):
        if self.cancel_key:
            get_cancel_registry().unregister(self.cancel_key)

    @property
    def cancelled(self):
        return self.stop is not None and self.stop.is_set()

    @property
    def timed_out(self):
        return self.deadline is not None and self.deadline.is_set() and not self.cancelled

    @property
    def continuing(self):
        return bool(self.pending or (self.speaker and self.speaker != self.owner)) and not self.cancelled

    def request(self, source, target, task, policy):
        """Accept exactly one transfer. The actual switch follows tool_result persistence."""
        if source != self.speaker or self.pending:
            return "This speaker cannot hand off again."
        if source == target or not policy.allows(source, target):
            return "This hand-off is not permitted."
        if self.depth >= policy.max_depth and target != self.owner:
            if source == self.owner:
                return "Hand-off limit reached. Complete the remaining work yourself or report what is blocked."
            return "Hand-off limit reached. Return to the host or finish your contribution."
        self.pending = (target, task, policy)
        return None

    def accept_peer(self, result, members):
        """Only the originating conversation can authorize a remote speaker's next hop."""
        from agent.tools.agent_delegate.agent_delegate import DelegationPolicy

        handoff = getattr(result, "handoff", None)
        if not isinstance(handoff, dict):
            return
        target, task = handoff.get("agent_id"), handoff.get("task")
        policy = DelegationPolicy.from_config(conf().get("agent_delegation"))
        if (
            target not in members
            or not isinstance(task, str)
            or not task.strip()
            or len(task) > policy.max_message_chars
        ):
            raise ValueError("Invalid handoff from teammate")
        error = self.request(self.speaker, target, task, policy)
        if error:
            raise ValueError(error)

    def seed_history(self, messages):
        """Preserve earlier conversation text for requests with no backing store."""
        if self.history is None or self.history:
            return
        from common.utils import message_text

        for message in messages:
            role = message.get("role")
            text = message_text(message.get("content"))
            if role in ("user", "assistant") and text:
                entry = {"role": role, "text": text}
                if role == "assistant":
                    entry["agent_id"] = message.get("agent_id") or self.speaker
                self.history.append(entry)

    def remember(self, query, answer):
        """Carry this request's text between speakers when the store is disabled."""
        if self.history is None or not self.continuing:
            return
        self.history.append({"role": "user", "text": query})
        if answer:
            self.history.append({"role": "assistant", "text": answer, "agent_id": self.speaker})

    def local_history(self):
        from bridge.agent_initializer import AgentInitializer

        messages = [{**row, "content": [{"type": "text", "text": row["text"]}]} for row in self.history or []]
        return AgentInitializer._attribute_history(messages, self.speaker)

    def advance(self, error=""):
        """Return the next ordinary input, or None once the host has finished."""
        if self.cancelled or not self.owner or not self.speaker:
            return None
        if self.timed_out:
            error = "The teammate timed out."
        self.deadline = None
        previous = self.speaker
        if self.pending and not error:
            target, task, policy = self.pending
            self.pending = None
            self.depth += 1
            self.speaker = target
            self.timeout = policy.timeout_seconds
            self.reviewing = False
            return f"[HANDOFF] {previous} → {target} (host: {self.owner})\n{task}"
        if previous == self.owner:
            return None
        # Review is an ordinary host turn. Keep the current request's hop count.
        self.pending = None
        self.speaker = self.owner
        self.reviewing = True
        note = t("执行失败。", "failed. ") if error else t("已结束本轮。", "finished. ")
        prompt = t(
            "请对照用户的原始需求和群聊中的实际成果，判断任务完成情况。"
            "如有遗漏或未验证的部分，请自行补齐，或用 agent_delegate 将剩余任务交给合适的成员。"
            "验收通过后再向用户交付结果并收尾。若遇到无法解决的阻碍，请明确说明未完成项和原因。",
            "Check the work in the conversation against the user's original request. "
            "Finish or verify outstanding work yourself, or use agent_delegate to assign it to a suitable teammate. "
            "Verify the result before delivery. If blocked, explain what remains unfinished and why.",
        )
        return f"[HANDOFF] {previous} {note}{prompt}"
