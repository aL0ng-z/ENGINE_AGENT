"""Lazy construction of configured chat-model clients at the platform boundary."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse


class ConfiguredChatModelFactory:
    """Construct chat models from one immutable settings/configuration view."""

    def __init__(self, config: Any, chat_model_type: type[Any] | None = None) -> None:
        self._config = config
        self._chat_model_type = chat_model_type

    def __call__(
        self,
        *,
        model: str | None,
        temperature: float,
        max_retries: int,
        planning_mode: str | None = None,
    ) -> Any:
        if planning_mode is not None:
            return self.create_agent_model(
                planning_mode=planning_mode,
                model=model,
                temperature=temperature,
                max_retries=max_retries,
            )
        api_key = self._config.openai_api_key
        if not api_key:
            raise ValueError("API Key not set, please configure OPENAI_API_KEY in .env file")
        chat_model_type = self._chat_model_type
        if chat_model_type is None:
            from langchain_openai import ChatOpenAI

            chat_model_type = ChatOpenAI
        arguments: dict[str, Any] = {
            "model": model or self._config.openai_model_name or "deepseek-chat",
            "temperature": temperature,
            "max_retries": max_retries,
            "api_key": api_key,
        }
        if self._config.openai_base_url:
            arguments["base_url"] = self._config.openai_base_url
        return chat_model_type(**arguments)

    def create_agent_model(
        self,
        *,
        planning_mode: str = "fast",
        model: str | None = None,
        temperature: float = 0.0,
        max_retries: int = 2,
    ) -> Any:
        """构建四角色共用的 DeepSeek 客户端；模式仅控制原生思考开关。"""

        if planning_mode not in {"fast", "deep"}:
            raise ValueError("planning_mode 必须是 fast 或 deep")
        api_key = self._config.openai_api_key
        if not api_key:
            raise ValueError("尚未配置模型 API Key，请设置 OPENAI_API_KEY")
        base_url = self._config.openai_base_url or "https://api.deepseek.com"
        if urlparse(base_url).hostname != "api.deepseek.com":
            raise ValueError("四角色工作流当前仅支持 DeepSeek 官方 API")
        from .deepseek import ReasoningChatDeepSeek

        model_type = self._chat_model_type or ReasoningChatDeepSeek
        return model_type(
            model=model or self._config.openai_model_name or "deepseek-chat",
            temperature=temperature,
            max_retries=max_retries,
            api_key=api_key,
            base_url=base_url,
            extra_body={"thinking": {"type": "enabled" if planning_mode == "deep" else "disabled"}},
        )


__all__ = ["ConfiguredChatModelFactory"]
