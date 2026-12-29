"""Codex SDK inference for the regular CowAgent tool loop.

Each inference is ephemeral. Stop at a dynamic tool request and let the host
apply its normal permissions, execute the tool and append its real result.
The next inference receives that history, including any denial or error.
"""

import hashlib
import json
import re
import time
from queue import Empty, Queue
from threading import BoundedSemaphore
from uuid import uuid4

from agent.external.acp import DEFERRED, AcpError
from agent.external.codex import app_server
from agent.external.spec import spec_from_profile
from agent.protocol.cancel import AgentCancelledError
from models.openai.responses_adapter import messages_to_input
from models.openai_compatible_bot import OpenAICompatibleBot

# Each model call runs its own App Server child; cap how many run at once.
# Codex reloads auth.json when another child has refreshed the token.
_MODEL_CALLS = BoundedSemaphore(4)
# Silence allowed between two App Server messages during a turn.
_IDLE_TIMEOUT = 300
# Parallel calls of one response arrive back to back; wait this long for more.
_TOOL_CALL_GRACE = 0.2
_BASE_INSTRUCTIONS = "You are the model powering CowAgent. Answer in the user's language."
_TOOL_EXECUTION_INSTRUCTIONS = (
    "CowAgent is the host for this conversation. It executes the supplied cowagent tools and "
    "controls their permissions. Use these tools for requested actions, including file edits "
    "and commands, when the appropriate tool is available. CowAgent will return the result "
    "or any permission denial. Report what the tools actually did. The App Server's local "
    "execution settings apply only to its own built-in tools and do not determine what "
    "CowAgent tools can do. Use CowAgent's current instructions and tool results to determine "
    "access instead of relying on previous assistant statements about permissions."
)


def _tool_alias(name):
    prefix = re.sub(r"[^a-zA-Z0-9_-]", "_", name)[:40]
    suffix = hashlib.sha256(name.encode()).hexdigest()[:12]
    return f"cow_{prefix}_{suffix}"


def _response_history(messages):
    history = messages_to_input(messages)
    for item in history:
        if item.get("type") == "function_call":
            item["name"] = _tool_alias(item["name"])
        elif "role" in item:
            item["type"] = "message"
            if isinstance(item["content"], str):
                kind = "output_text" if item["role"] == "assistant" else "input_text"
                item["content"] = [{"type": kind, "text": item["content"]}]
    return history


def _turn_input(history):
    if history and history[-1].get("role") == "user":
        parts = history.pop()["content"]
        return [
            {"type": "image", "url": part["image_url"]}
            if part["type"] == "input_image"
            else {"type": "text", "text": part["text"]}
            for part in parts
        ]
    return [{"type": "text", "text": "Continue using the conversation and any tool results above."}]


def _usage(params):
    tokens = params["tokenUsage"]["total"]
    return {
        "prompt_tokens": tokens["inputTokens"],
        "completion_tokens": tokens["outputTokens"],
        "total_tokens": tokens["totalTokens"],
        "prompt_tokens_details": {"cached_tokens": tokens.get("cachedInputTokens", 0)},
    }


def _chunk(model, delta=None, finish=None, usage=None):
    chunk = {"model": model, "choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}]}
    if usage is not None:
        chunk["usage"] = usage
    return chunk


class CodexModel(OpenAICompatibleBot):
    def __init__(self, profile):
        self.profile = profile

    def call_with_tools(self, messages, tools=None, stream=False, **kwargs):
        chunks = self._stream(messages, tools, kwargs)
        if stream:
            return chunks
        content = []
        tool_calls: list = []
        usage: dict = {}
        model = finish = None
        for chunk in chunks:
            if chunk.get("error"):
                return chunk
            model = chunk["model"]
            choice = chunk["choices"][0]
            delta = choice["delta"]
            content.append(delta.get("content", ""))
            tool_calls.extend({k: v for k, v in call.items() if k != "index"} for call in delta.get("tool_calls", []))
            usage = chunk.get("usage", usage)
            finish = choice.get("finish_reason") or finish
        message: dict = {"role": "assistant", "content": "".join(content)}
        if tool_calls:
            message["tool_calls"] = tool_calls
        return {
            "model": model,
            "choices": [
                {"index": 0, "message": message, "finish_reason": finish},
            ],
            "usage": usage,
        }

    def _stream(self, messages, tools, options):
        system = options.get("system")
        converted = self._convert_messages_to_openai_format(messages)
        if converted and converted[0].get("role") == "system":
            system = system or converted[0]["content"]
            converted = converted[1:]
        history = _response_history(converted)
        inputs = _turn_input(history)

        dynamic_tools = []
        names = {}
        for tool in self._convert_tools_to_openai_format(tools) or []:
            function = tool["function"]
            name = function["name"]
            alias = _tool_alias(name)
            names[alias] = name
            dynamic_tools.append(
                {
                    "type": "function",
                    "name": alias,
                    "description": function.get("description") or "",
                    "inputSchema": function.get("parameters") or {"type": "object", "properties": {}},
                    "deferLoading": False,
                }
            )
        events: Queue = Queue()
        cancel = options.get("cancel_event")

        def notify(method, params):
            if method != "item/tool/call":
                events.put((method, params))

        def request(method, params):
            if method != "item/tool/call":
                raise AcpError(f"Unexpected Codex request: {method}")
            events.put((method, params))
            return DEFERRED

        try:
            while not _MODEL_CALLS.acquire(timeout=0.2):
                _check_cancel(cancel)
            try:
                _check_cancel(cancel)
                with app_server(spec_from_profile(self.profile), notify, request, cancel_event=cancel) as server:
                    yield from self._infer(server, events, system, dynamic_tools, names, history, inputs, cancel)
            finally:
                _MODEL_CALLS.release()
        except (AcpError, OSError, ValueError) as exc:
            _check_cancel(cancel)
            yield {"error": True, "message": str(exc), "status_code": 400 if isinstance(exc, ValueError) else 503}

    def _infer(self, server, events, system, dynamic_tools, names, history, inputs, cancel):
        result = server.request(
            "thread/start",
            {
                "isolatedDynamicTools": True,
                "ephemeral": True,
                "approvalPolicy": "never",
                "sandbox": "read-only",
                "environments": [],
                "baseInstructions": _BASE_INSTRUCTIONS,
                "developerInstructions": _TOOL_EXECUTION_INSTRUCTIONS,
                "config": {"include_permissions_instructions": False, "include_environment_context": False},
                "dynamicTools": dynamic_tools,
            },
            timeout=30,
        )
        thread = result.get("thread") or {}
        if result.get("isolatedDynamicTools") is not True or thread.get("ephemeral") is not True:
            raise ValueError("Codex CLI did not confirm isolated, ephemeral tools. Update Codex CLI and retry.")
        thread_id = thread["id"]
        _check_cancel(cancel)
        # Send the agent's private instructions and transcript only after confirming isolation.
        if system:
            history.insert(
                0, {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": system}]}
            )
        if history:
            server.request("thread/inject_items", {"threadId": thread_id, "items": history}, timeout=30)
        turn = {"threadId": thread_id, "input": inputs}
        _check_cancel(cancel)
        turn_id = server.request("turn/start", turn, timeout=30)["turn"]["id"]
        model = result.get("model") or "codex"
        usage = None
        streamed_items = set()
        calls: list = []
        deadline = time.monotonic() + _IDLE_TIMEOUT
        while True:
            _check_cancel(cancel)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                if not calls:
                    raise TimeoutError("Codex stopped responding.")
                yield _chunk(model, {"tool_calls": calls})
                yield _chunk(model, finish="tool_calls", usage=usage)
                return
            try:
                method, params = events.get(timeout=min(remaining, 0.2))
            except Empty:
                if not server.alive:
                    raise AcpError("Codex exited before completing the turn.") from None
                continue
            if params.get("threadId") != thread_id or params.get("turnId", turn_id) != turn_id:
                continue
            if not calls:
                deadline = time.monotonic() + _IDLE_TIMEOUT
            if method == "item/tool/call":
                name = names.get(params.get("tool")) if not params.get("namespace") else None
                arguments = params.get("arguments")
                if not name or not isinstance(arguments, dict):
                    raise ValueError("Codex requested an invalid or unavailable CowAgent tool.")
                calls.append(
                    {
                        "index": len(calls),
                        "type": "function",
                        "id": "call_cow_" + uuid4().hex,
                        "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)},
                    }
                )
                deadline = time.monotonic() + _TOOL_CALL_GRACE
            elif method == "item/agentMessage/delta":
                streamed_items.add(params.get("itemId"))
                yield _chunk(model, {"content": params["delta"]})
            elif method == "item/completed":
                item = params["item"]
                if item["type"] == "agentMessage" and item["id"] not in streamed_items and item.get("text"):
                    yield _chunk(model, {"content": item["text"]})
            elif method == "thread/tokenUsage/updated":
                usage = _usage(params)
            elif method == "turn/completed" and params["turn"]["id"] == turn_id:
                turn = params["turn"]
                if turn["status"] != "completed":
                    error = turn.get("error") or {}
                    message = error.get("message") or f"Codex turn {turn['status']}."
                    raise AcpError(message)
                yield _chunk(model, finish="stop", usage=usage)
                return


def _check_cancel(cancel):
    # Closing the dedicated child also interrupts a turn with no output.
    if cancel is not None and cancel.is_set():
        raise AgentCancelledError("cancelled during Codex inference")
