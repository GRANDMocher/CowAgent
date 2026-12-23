from copy import deepcopy

import pytest

from models.chatgpt.chat_gpt_session import ChatGPTSession
from models.dashscope.dashscope_session import DashscopeSession
from models.deepseek.deepseek_bot import DeepSeekBot
from models.deepseek.deepseek_session import DeepSeekSession
from models.doubao.doubao_session import DoubaoSession
from models.mimo.mimo_bot import MimoBot
from models.mimo.mimo_session import MimoSession
from models.minimax.minimax_session import MinimaxSession
from models.modelscope.modelscope_session import ModelScopeSession
from models.moonshot.moonshot_session import MoonshotSession
from models.qianfan.qianfan_session import QianfanSession
from models.zhipuai.zhipu_ai_session import ZhipuAISession


@pytest.mark.parametrize(
    "session_cls",
    [
        ChatGPTSession,
        DashscopeSession,
        DeepSeekSession,
        DoubaoSession,
        MimoSession,
        MinimaxSession,
        ModelScopeSession,
        MoonshotSession,
        QianfanSession,
        ZhipuAISession,
    ],
)
def test_history_budget_preserves_prompt_and_latest_question(session_cls):
    session = session_cls("session", system_prompt="sys")
    session.calc_tokens = lambda: sum(len(m["content"]) for m in session.messages)
    session.add_query("old")
    session.add_reply("answer")
    session.add_query("long question")
    assert session.discard_exceeding(5) == 16
    assert [m["content"] for m in session.messages] == ["sys", "long question"]
    session.add_reply("response")
    assert session.discard_exceeding(5) == 3
    assert [m["content"] for m in session.messages] == ["sys"]


def test_budget_estimate_when_tokenizer_unavailable():
    session = DeepSeekSession("s", "system")
    session.add_query("q")
    session.add_reply("a")

    def unavailable():
        raise RuntimeError("no tokenizer")

    session.calc_tokens = unavailable
    with pytest.raises(RuntimeError):
        session.discard_exceeding(10)
    assert session.discard_exceeding(10, 25) == 5
    assert len(session.messages) == 1


@pytest.mark.parametrize("bot_cls", [DeepSeekBot, MimoBot])
def test_reasoning_and_tool_result_conversion(bot_cls):
    bot = object.__new__(bot_cls)
    messages = [
        {"role": "assistant", "content": "earlier"},
        {
            "role": "assistant",
            "content": [
                {"type": "thinking", "thinking": "reason"},
                {"type": "tool_use", "id": "t", "name": "read", "input": {}},
            ],
        },
        {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": "t", "content": {"ok": True}},
                {"type": "text", "text": "follow up"},
            ],
        },
    ]
    before = deepcopy(messages)
    converted = bot._convert_messages_to_openai_format(messages)
    assert messages == before
    assert converted[0]["reasoning_content"] == ""
    assert converted[1]["content"] is None
    assert converted[1]["reasoning_content"] == "reason"
    assert converted[1]["tool_calls"][0]["function"] == {"name": "read", "arguments": "{}"}
    assert converted[2] == {"role": "tool", "tool_call_id": "t", "content": '{"ok": true}'}
    assert converted[3] == {"role": "user", "content": "follow up"}
    tools = [{"name": "read", "description": "Read", "input_schema": {"type": "object"}}]
    result = bot._convert_tools_to_openai_format(tools)
    assert result[0]["function"]["parameters"] == {"type": "object"}
    assert bot._convert_tools_to_openai_format(result) == result
    assert bot._convert_tools_to_openai_format([]) is None
