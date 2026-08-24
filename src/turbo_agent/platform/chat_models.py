"""Lazy construction of configured chat-model clients at the platform boundary."""

from __future__ import annotations

from typing import Any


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
    ) -> Any:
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


__all__ = ["ConfiguredChatModelFactory"]
