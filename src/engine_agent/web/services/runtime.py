"""Injectable Web workflow configuration and validation policy."""

from __future__ import annotations

import ipaddress
from contextlib import contextmanager
from threading import Condition, RLock
import re
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any
from types import SimpleNamespace
from urllib.parse import urlsplit

from langchain_core.messages import AIMessage, HumanMessage

from engine_agent.orchestration.adapters.langgraph.state import MultiAgentState
from engine_agent.platform.paths import RuntimePaths
from engine_agent.platform.settings import Settings, load_settings

from .state import SessionStateService
from .runtime_settings import runtime_settings_payload, save_runtime_settings


class ServiceClosing(RuntimeError):
    """关闭已开始，不能再取得工作流或提交工程任务。"""

    def __init__(self):
        super().__init__("服务正在关闭，请稍后重新连接")


class RuntimeConfigService:
    """Own API credentials, workflow replacement, and initialized status."""

    def __init__(
        self,
        state: SessionStateService,
        *,
        settings_factory: Callable[[], Settings] | None = None,
        workflow_factory: Callable[[], Any] | None = None,
        connection_tester: Callable[[str, str, str], None] | None = None,
    ) -> None:
        self.state = state
        self.settings_factory = settings_factory or load_settings
        self.workflow_factory = workflow_factory or self._create_workflow
        self.connection_tester = connection_tester or self._test_connection
        self.engineering = None
        self.settings = self.settings_factory()
        self.workflow: Any | None = None
        self.initialized = False
        self.lifecycle_lock = RLock()
        self._requests_finished = Condition(self.lifecycle_lock)
        self.active_requests = 0
        self._active_writes = 0
        self.closing = False

    def require_open(self):
        if self.closing:
            raise ServiceClosing()

    def begin_close(self):
        with self.lifecycle_lock:
            self.closing = True

    def wait_for_requests(self):
        with self._requests_finished:
            self._requests_finished.wait_for(
                lambda: self.active_requests == 0 and self._active_writes == 0
            )

    def begin_write_request(self):
        with self.lifecycle_lock:
            self.require_open()
            self._active_writes += 1

    def end_write_request(self):
        with self._requests_finished:
            self._active_writes -= 1
            self._requests_finished.notify_all()

    def close_workflow(self):
        workflow = self.workflow
        if callable(getattr(workflow, "close", None)):
            workflow.close()
        self.workflow = None
        self.initialized = False

    @contextmanager
    def use_workflow(self):
        """取得当前工作流并持有请求租约，配置切换不能关闭在途实例。"""
        with self.lifecycle_lock:
            self.require_open()
            workflow = self.workflow
            self.active_requests += 1
        try:
            yield workflow
        finally:
            with self.lifecycle_lock:
                self.active_requests -= 1
                self._requests_finished.notify_all()

    def _create_workflow(self):
        from engine_agent.orchestration.adapters.langgraph.native_graph import NativeAgentWorkflow

        workflow = NativeAgentWorkflow(
            settings=self.settings,
            checkpoint_path=(RuntimePaths.for_agent(self.settings) if self.engineering
                             else RuntimePaths.from_settings(self.settings)).graph_state_db,
            **({"loop_runner": self.engineering.loop_runner} if self.engineering else {}),
        )
        return workflow

    def validate_base_url(self, base_url: str) -> str:
        if not isinstance(base_url, str) or not base_url.strip() or len(base_url) > 2048:
            raise ValueError("基础URL必须是长度不超过 2048 的非空字符串")
        base_url = base_url.strip()
        parsed = urlsplit(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("基础URL必须是有效的 http:// 或 https:// 地址")
        if parsed.username or parsed.password or parsed.fragment:
            raise ValueError("基础URL不能包含用户凭据或片段标识")
        hostname = parsed.hostname.rstrip(".").lower()
        try:
            address = ipaddress.ip_address(hostname)
        except ValueError:
            address = None
        if address and (address.is_link_local or address.is_multicast or address.is_unspecified):
            raise ValueError("基础URL不能指向链路本地、组播或未指定地址")
        allowed_hosts = {
            item.strip().rstrip(".").lower()
            for item in (
                self.settings.environment_value("ENGINE_AGENT_ALLOWED_API_HOSTS", "") or ""
            ).split(",")
            if item.strip()
        }
        if allowed_hosts and hostname not in allowed_hosts:
            raise ValueError("基础URL主机不在 ENGINE_AGENT_ALLOWED_API_HOSTS 白名单中")
        return base_url.rstrip("/")

    def _validate_values(
        self, api_key: Any, base_url: Any, model_name: Any
    ) -> tuple[str, str, str]:
        if not all([api_key, base_url, model_name]):
            raise ValueError(
                "需通过前端输入或 .env 配置 " "OPENAI_API_KEY/OPENAI_BASE_URL/OPENAI_MODEL_NAME"
            )
        validated_url = self.validate_base_url(base_url)
        if not isinstance(model_name, str) or not re.fullmatch(
            r"[A-Za-z0-9._:/-]{1,200}", model_name
        ):
            raise ValueError("模型名称格式无效")
        if not isinstance(api_key, str) or len(api_key) > 10000:
            raise ValueError("API Key 格式无效")
        return api_key, validated_url, model_name

    @staticmethod
    def _test_connection(api_key: str, base_url: str, model_name: str) -> None:
        from engine_agent.platform.chat_models import ConfiguredChatModelFactory

        test_llm = ConfiguredChatModelFactory(SimpleNamespace(
            openai_model_name=model_name, openai_api_key=api_key, openai_base_url=base_url,
        )).create_agent_model(planning_mode="fast", max_retries=0)
        result = test_llm.invoke([HumanMessage(content="测试连接")])
        if not result or not result.content:
            raise RuntimeError("API测试调用失败：未能获取有效响应")

    def initialize_from_env(self) -> bool:
        settings = self.settings
        values = (
            settings.openai_api_key,
            settings.openai_base_url,
            settings.openai_model_name,
        )
        if not all(values):
            self.initialized = False
            self.workflow = None
            print("[Web] ⚠️ .env 中未找到完整的API配置，需要前端配置")
            return False
        try:
            api_key, base_url, model_name = self._validate_values(*values)
            self.workflow = self.workflow_factory()
            self.initialized = True
            print("[Web] ✅ 工作流初始化成功，可以直接对话")
            return True
        except Exception as exc:
            self.initialized = False
            self.workflow = None
            print(f"[Web] ❌ 工作流初始化失败: {exc}")
            return False

    def configure(self, data: Mapping[str, Any]) -> str:
        client_values = {
            "api_key": data.get("api_key"),
            "base_url": data.get("base_url"),
            "model_name": data.get("model_name"),
        }
        if any(client_values.values()):
            if not all(client_values.values()):
                raise ValueError("前端配置必须同时提供 api_key、base_url 和 model_name")
            values = (
                client_values["api_key"],
                client_values["base_url"],
                client_values["model_name"],
            )
        else:
            settings = self.settings
            values = (
                settings.openai_api_key,
                settings.openai_base_url,
                settings.openai_model_name,
            )
        api_key, base_url, model_name = self._validate_values(*values)

        configured_settings = replace(
            self.settings,
            openai_api_key=api_key,
            openai_base_url=base_url,
            openai_model_name=model_name,
        )
        previous_settings = self.settings
        previous_workflow = self.workflow
        previous_initialized = self.initialized
        try:
            print("[Web] 配置信息：")
            print("  - API Key: [已配置，日志不显示]")
            print(f"  - Base URL: {base_url}")
            print(f"  - Model: {model_name}")
            print("[Web] 测试API连接...")
            self.connection_tester(api_key, base_url, model_name)
            self.settings = configured_settings
            self.workflow = self.workflow_factory()
            if self.engineering and all(client_values.values()):
                from .runtime_settings import update_env_file
                update_env_file(self.settings.project_root / ".env", {
                    "OPENAI_API_KEY": api_key, "OPENAI_BASE_URL": base_url, "OPENAI_MODEL_NAME": model_name})
                self.engineering.call("host_reload_model", {})
            self.initialized = True
            self.state.clear_all_presentations()
        except Exception:
            if self.workflow is not previous_workflow and callable(getattr(self.workflow, "close", None)):
                self.workflow.close()
            self.settings = previous_settings
            self.workflow = previous_workflow
            self.initialized = previous_initialized
            raise
        print("[Web] 多智能体工作流已初始化")
        if previous_workflow is not self.workflow and callable(getattr(previous_workflow, "close", None)):
            previous_workflow.close()
        return model_name

    def engineering_settings(self) -> dict:
        if self.engineering:
            return self.engineering.call("host_settings_get", {})
        return runtime_settings_payload(self.settings)

    def update_engineering_settings(self, values: object) -> dict:
        # 新工程任务从 metadata 取得此快照，不替换工作流或清空会话。
        if self.engineering:
            return self.engineering.call("host_settings_update", {"values": values})
        self.settings = save_runtime_settings(self.settings, values)
        return self.engineering_settings()

    @staticmethod
    def extract_final_message(state: MultiAgentState) -> str:
        if state.get("final_result"):
            return state["final_result"]
        for message in reversed(state.get("messages", [])):
            if isinstance(message, AIMessage):
                return message.content
        return "处理完成"


__all__ = ["RuntimeConfigService"]
