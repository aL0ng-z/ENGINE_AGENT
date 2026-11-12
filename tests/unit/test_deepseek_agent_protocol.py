"""通过 HTTP 替身验证官方 Agent 的多轮工具协议，不触及在线服务。"""

import json
from types import SimpleNamespace

import httpx
import pytest
from langchain.agents import create_agent
from langchain.agents.structured_output import ToolStrategy
from langchain_core.messages import HumanMessage, ToolMessage
from langchain_core.tools import tool
from langchain_deepseek import ChatDeepSeek
from openai import InternalServerError
from pydantic import BaseModel

from engine_agent.platform.chat_models import ConfiguredChatModelFactory


def factory(**changes):
    return ConfiguredChatModelFactory(
        SimpleNamespace(
            **{
                "openai_api_key": "test-key",
                "openai_base_url": "https://api.deepseek.com",
                "openai_model_name": "deepseek-v4-pro",
                **changes,
            }
        )
    )


@pytest.mark.parametrize("mode,thinking", [("fast", "disabled"), ("deep", "enabled")])
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("base_url", ["https://api.deepseek.com", "https://gateway.example/v1"])
def test_official_agent_roundtrip_preserves_reasoning_and_tools(mode, thinking, streaming, base_url):
    requests = []

    def respond(request):
        assert str(request.url) == base_url + "/chat/completions"
        payload = json.loads(request.content)
        requests.append(payload)
        step = len(requests)
        assert payload["thinking"] == {"type": thinking}
        assert payload["model"] == "deepseek-v4-pro"
        messages = payload["messages"]
        previous = [m for m in messages if m["role"] == "assistant"]
        assert [m["reasoning_content"] for m in previous] == [
            f"reasoning-{i}" for i in range(1, step)
        ]
        results = [m for m in messages if m["role"] == "tool"]
        assert [m["tool_call_id"] for m in results] == [f"call-{i}" for i in range(1, step)]
        assert [m["content"] for m in results] == ["6", "12"][: step - 1]
        response = {"role": "assistant", "content": "12" if step == 3 else ""}
        response["reasoning_content"] = f"reasoning-{step}"
        if step < 3:
            response["tool_calls"] = [
                {
                    "id": f"call-{step}",
                    "type": "function",
                    "function": {"name": "double", "arguments": json.dumps({"value": 3 * step})},
                }
            ]
        finish = "stop" if step == 3 else "tool_calls"
        envelope = {"id": f"completion-{step}", "model": "deepseek-v4-pro", "created": 1}
        if not payload["stream"]:
            return httpx.Response(
                200,
                json={
                    **envelope,
                    "object": "chat.completion",
                    "choices": [{"index": 0, "message": response, "finish_reason": finish}],
                },
            )
        # 思考字段及工具参数分片，确保官方合并后仍可用于下一次请求。
        deltas = [
            {"role": "assistant", "reasoning_content": "reasoning"},
            {"reasoning_content": f"-{step}"},
        ]
        if step < 3:
            call = response["tool_calls"][0]
            deltas.extend(
                [
                    {
                        "tool_calls": [
                            {
                                **call,
                                "index": 0,
                                "function": {"name": "double", "arguments": '{"value": '},
                            }
                        ]
                    },
                    {"tool_calls": [{"index": 0, "function": {"arguments": str(3 * step) + "}"}}]},
                ]
            )
        else:
            deltas.append({"content": "12"})
        events = [
            {
                **envelope,
                "object": "chat.completion.chunk",
                "choices": [{"index": 0, "delta": d, "finish_reason": None}],
            }
            for d in deltas
        ]
        events.append(
            {
                **envelope,
                "object": "chat.completion.chunk",
                "choices": [{"index": 0, "delta": {}, "finish_reason": finish}],
            }
        )
        body = "".join(f"data: {json.dumps(event)}\n\n" for event in events) + "data: [DONE]\n\n"
        return httpx.Response(200, text=body, headers={"Content-Type": "text/event-stream"})

    calls = []

    @tool
    def double(value: int) -> int:
        """将已知整数乘以二。"""
        calls.append(value)
        return value * 2

    model = factory(openai_base_url=base_url).create_agent_model(planning_mode=mode, max_retries=0)
    assert isinstance(model, ChatDeepSeek)
    assert str(model.root_client.base_url).rstrip("/") == base_url
    # 只替换 HTTP 传输；官方 SDK、模型适配器与 Agent 图均实际执行。
    from openai import OpenAI

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        sdk = OpenAI(
            api_key="test-key",
            base_url=base_url,
            http_client=client,
            max_retries=0,
        )
        model.root_client = sdk
        model.client = sdk.chat.completions
        model.streaming = streaming
        graph = create_agent(model, [double])
        result = graph.invoke({"messages": [HumanMessage(content="Double 3 twice.")]})
    assert calls == [3, 6]
    assert len(requests) == 3
    assert result["messages"][-1].content == "12"
    assert len([m for m in result["messages"] if isinstance(m, ToolMessage)]) == 2


def test_model_failure_propagates_without_rule_fallback():
    from openai import OpenAI

    def fail(request):
        return httpx.Response(503, json={"error": {"message": "temporarily unavailable"}})

    model = factory().create_agent_model(max_retries=0)
    with httpx.Client(transport=httpx.MockTransport(fail)) as client:
        sdk = OpenAI(api_key="test-key", http_client=client, max_retries=0)
        model.root_client = sdk
        model.client = sdk.chat.completions
        with pytest.raises(InternalServerError):
            create_agent(model, []).invoke({"messages": [HumanMessage(content="hello")]})


def test_unsupported_mode_is_an_explicit_error():
    with pytest.raises(ValueError, match="planning_mode"):
        factory().create_agent_model(planning_mode="unknown")


def test_deepseek_thinking_accepts_official_structured_output_strategy():
    from openai import OpenAI

    class Answer(BaseModel):
        answer: str

    def respond(request):
        payload = json.loads(request.content)
        assert payload["tool_choice"] == "auto"
        assert payload["parallel_tool_calls"] is False
        return httpx.Response(
            200,
            json={
                "id": "structured",
                "model": "deepseek-v4-pro",
                "created": 1,
                "object": "chat.completion",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "reasoning_content": "test",
                            "tool_calls": [
                                {
                                    "id": "answer-1",
                                    "type": "function",
                                    "function": {
                                        "name": "Answer",
                                        "arguments": '{"answer": "complete"}',
                                    },
                                }
                            ],
                        },
                    }
                ],
            },
        )

    model = factory().create_agent_model(planning_mode="deep", max_retries=0)
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        sdk = OpenAI(api_key="test-key", http_client=client, max_retries=0)
        model.root_client = sdk
        model.client = sdk.chat.completions
        result = create_agent(model, [], response_format=ToolStrategy(Answer)).invoke(
            {"messages": [HumanMessage(content="Respond with Answer.")]}
        )
    assert result["structured_response"].answer == "complete"
