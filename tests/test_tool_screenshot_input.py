"""Screenshots returned by tools go straight to a vision-capable main model.

A screenshot tool saves the PNG and reports it on ``ToolResult.ext_data``.
``_prepare_messages`` attaches those images to the user message that carries
the tool_result (only while the run lasts, never into stored history) when the
main model can see images; a model without vision gets a note pointing at the
saved path so the vision tool still works. Provider adapters move the image
blocks into the user message that follows the tool results.
"""

from types import SimpleNamespace

import pytest

from agent.protocol.agent_stream import (
    AgentStreamExecutor,
    _TOOL_IMAGE_ATTACHED,
    _TOOL_IMAGE_NOT_ATTACHED,
)
from agent.tools.base_tool import BaseTool, ToolResult
from agent.tools.vision.vision import Vision
from config import conf
from models.claudeapi.claude_api_bot import ClaudeAPIBot

PIXEL_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
    b"\x00\x00\x00\rIDATx\x9cc\xf8\xff\xff?\x00\x05\xfe\x02\xfe\xa7V\xbd\xfa\x00\x00\x00\x00IEND\xaeB`\x82"
)


class _Model:
    def __init__(self, bot=None):
        self.model = "vision-main"
        self.bot = bot or SimpleNamespace(supports_vision=True)

    def catalog_model_meta(self):
        return {}


class _ShotTool(BaseTool):
    """A tool that saves a PNG and reports its path through ext_data."""

    name = "fake_shot"
    params = {"type": "object", "properties": {}}

    def __init__(self, path):
        self.path = path

    def execute(self, params):
        return ToolResult.success(
            f"Screenshot saved to: {self.path}",
            ext_data={"images": [self.path]},
        )


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    (tmp_path / "tmp").mkdir()
    (tmp_path / "tmp" / "shot.png").write_bytes(PIXEL_PNG)
    monkeypatch.setitem(conf(), "tools", {})
    monkeypatch.setitem(conf(), "use_linkai", False)
    return tmp_path


def _executor(workspace, bot=None):
    path = str(workspace / "tmp" / "shot.png")
    tool = _ShotTool(path)
    vision = Vision({"cwd": str(workspace)})
    agent = SimpleNamespace(name="t", messages=[], tools=[], workspace_dir=None,
                            memory_manager=None, _current_session_id="s",
                            _current_agent_id="default")
    ex = AgentStreamExecutor(
        agent=agent, model=_Model(bot=bot), system_prompt="",
        tools=[tool, vision], max_turns=3,
    )
    ex.run_user_message = {"role": "user", "content": [{"type": "text", "text": "take a screenshot"}]}
    ex.messages.append(ex.run_user_message)
    return ex, tool, path


def _run_screenshot(ex):
    """Execute the shot tool and append the messages the loop would append."""
    ex._execute_tool({"id": "call_shot", "name": "fake_shot", "arguments": {}})
    ex.messages.append({
        "role": "assistant",
        "content": [{"type": "tool_use", "id": "call_shot", "name": "fake_shot", "input": {}}],
    })
    ex.messages.append({
        "role": "user",
        "content": [{
            "type": "tool_result",
            "tool_use_id": "call_shot",
            "content": "Screenshot saved to: <path>",
        }],
    })


def _images(messages):
    return [
        b for m in messages if isinstance(m.get("content"), list)
        for b in m["content"]
        if isinstance(b, dict) and b.get("type") == "image_url"
    ]


def _notes(messages, note):
    return [
        b for m in messages if isinstance(m.get("content"), list)
        for b in m["content"]
        if isinstance(b, dict) and b.get("text") == note
    ]


def test_tool_screenshot_rides_on_the_tool_result_message(workspace):
    ex, _, _ = _executor(workspace)
    _run_screenshot(ex)

    sent = ex._prepare_messages()

    tool_msg = sent[-1]
    assert tool_msg["content"][0]["type"] == "tool_result"
    assert tool_msg["content"][1] == {"type": "text", "text": _TOOL_IMAGE_ATTACHED}
    assert tool_msg["content"][2]["type"] == "image_url"
    assert tool_msg["content"][2]["image_url"]["url"].startswith("data:image/png;base64,")
    assert len(_images(sent)) == 1
    assert ex._images_in_request is True
    # Stored history keeps the text-only tool_result: the image is transient.
    assert _images(ex.messages) == []
    assert _notes(ex.messages, _TOOL_IMAGE_ATTACHED) == []


def test_tool_screenshot_stays_out_when_the_main_model_has_no_vision(workspace):
    ex, _, _ = _executor(workspace, bot=SimpleNamespace(supports_vision=False))
    _run_screenshot(ex)

    sent = ex._prepare_messages()

    assert _images(sent) == []
    assert len(_notes(sent, _TOOL_IMAGE_NOT_ATTACHED)) == 1
    assert ex._images_in_request is False
    # The tool result text still carries the saved path for the vision tool.
    assert "Screenshot saved to:" in sent[-1]["content"][0]["content"]


def test_tool_screenshot_is_dropped_after_the_provider_rejects_images(workspace):
    ex, _, _ = _executor(workspace)
    _run_screenshot(ex)
    ex._run_images_disabled = True

    sent = ex._prepare_messages()

    assert _images(sent) == []
    assert len(_notes(sent, _TOOL_IMAGE_NOT_ATTACHED)) == 1


def test_tool_images_reset_between_runs(workspace):
    ex, _, _ = _executor(workspace)
    _run_screenshot(ex)
    assert "call_shot" in ex._tool_result_images

    ex._tool_result_images = {}
    sent = ex._prepare_messages()

    assert _images(sent) == []
    assert _notes(sent, _TOOL_IMAGE_NOT_ATTACHED) == []


# ----------------------------------------------------------------------
# Provider adapters
# ----------------------------------------------------------------------
def _tool_image_message():
    return {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "call_1", "content": "Screenshot saved to: /tmp/s.png"},
        {"type": "text", "text": "linked"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}},
    ]}


def _tool_use_history():
    return [
        {"role": "assistant", "content": [
            {"type": "tool_use", "id": "call_1", "name": "browser", "input": {}},
        ]},
        _tool_image_message(),
    ]


def test_openai_compatible_moves_tool_images_into_a_following_user_message():
    from models.openai_compatible_bot import OpenAICompatibleBot

    bot = OpenAICompatibleBot.__new__(OpenAICompatibleBot)
    out = bot._convert_messages_to_openai_format(_tool_use_history())

    assert out[0]["role"] == "assistant" and out[0]["tool_calls"][0]["id"] == "call_1"
    assert out[1] == {"role": "tool", "tool_call_id": "call_1", "content": "Screenshot saved to: /tmp/s.png"}
    assert out[2] == {"role": "user", "content": [
        {"type": "text", "text": "linked"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}},
    ]}


def test_deepseek_moves_tool_images_into_a_following_user_message():
    from models.deepseek.deepseek_bot import DeepSeekBot

    bot = DeepSeekBot.__new__(DeepSeekBot)
    out = bot._convert_messages_to_openai_format(_tool_use_history())

    assert out[1]["role"] == "tool"
    assert out[-1]["role"] == "user"
    assert out[-1]["content"][1]["type"] == "image_url"


def test_dashscope_moves_tool_images_into_a_following_user_message():
    from models.dashscope.dashscope_bot import DashscopeBot

    bot = DashscopeBot.__new__(DashscopeBot)
    out = bot._convert_messages_to_dashscope_format(_tool_use_history())

    assert out[1]["role"] == "tool"
    assert out[-1] == {"role": "user", "content": [
        {"type": "text", "text": "linked"},
        {"image": "data:image/png;base64,QUJD"},
    ]}


def test_claude_keeps_tool_result_and_converts_screenshot_block():
    out = ClaudeAPIBot._sanitize_message(_tool_image_message())

    assert out["content"][0]["type"] == "tool_result"
    assert out["content"][1] == {"type": "text", "text": "linked"}
    assert out["content"][2] == {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/png", "data": "QUJD"},
    }


def test_gemini_puts_tool_screenshot_inline_data_with_the_function_response(monkeypatch):
    from models.gemini import google_gemini_bot
    from models.gemini.google_gemini_bot import GoogleGeminiBot

    class _Resp:
        status_code = 200
        text = ""

        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": "ok"}]}, "finishReason": "STOP"}]}

    captured = {}

    def fake_post(url, headers=None, json=None, **kwargs):
        captured["payload"] = json
        return _Resp()

    monkeypatch.setitem(conf(), "gemini_api_key", "test")
    monkeypatch.setattr(google_gemini_bot.requests, "post", fake_post)
    bot = GoogleGeminiBot.__new__(GoogleGeminiBot)
    messages = [
        {"role": "user", "content": "look"},
        *_tool_use_history(),
    ]
    bot.call_with_tools(messages, tools=[], stream=False, model="gemini-2.5-flash")

    contents = captured["payload"]["contents"]
    parts = [p for c in contents for p in c["parts"]]
    assert any("functionResponse" in p for p in parts)
    assert any(p.get("inlineData") == {"mimeType": "image/png", "data": "QUJD"} for p in parts)
