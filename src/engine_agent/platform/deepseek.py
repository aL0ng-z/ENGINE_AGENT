"""DeepSeek 官方模型集成的出站协议适配。

langchain-deepseek 1.1.1 已保留普通/流式响应的 reasoning_content，
但继承的 OpenAI 消息序列化会丢弃该字段。这里补齐出站消息与
供应商支持的工具选择参数，模型调用、工具循环、流式合并仍由官方组件负责。
"""

from __future__ import annotations

from typing import Any

from langchain_core.messages import AIMessage
from langchain_deepseek import ChatDeepSeek


class ReasoningChatDeepSeek(ChatDeepSeek):
    """保留工具对话中供应商要求回传的 reasoning_content。"""

    def _get_request_payload(
        self, input_: Any, *, stop: list[str] | None = None, **kwargs: Any
    ) -> dict:
        messages = self._convert_input(input_).to_messages()
        payload = super()._get_request_payload(messages, stop=stop, **kwargs)
        # 层级交接首期按顺序执行；由供应商限制每次只返回一个工具调用。
        payload["parallel_tool_calls"] = False
        # DeepSeek 思考模式不接受 required/指定函数。官方 ToolStrategy 会
        # 传入 required；保持它的结构化结果处理，仅将选择方式改为 auto。
        thinking = payload.get("extra_body", {}).get("thinking", {})
        if thinking.get("type") == "enabled" and payload.get("tool_choice") not in (
            None,
            "auto",
            "none",
        ):
            payload["tool_choice"] = "auto"
        for original, serialized in zip(messages, payload["messages"], strict=True):
            if isinstance(original, AIMessage):
                reasoning = original.additional_kwargs.get("reasoning_content")
                if reasoning is not None:
                    serialized["reasoning_content"] = reasoning
        return payload
