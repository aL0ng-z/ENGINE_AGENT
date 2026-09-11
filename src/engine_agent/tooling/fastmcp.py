"""FastMCP 传输适配器：把现有 ToolSpec 注册为 FastMCP 工具。

EngineAgent 0.3 刻意不依赖 FastMCP（见 tooling/mcp.py 文件头注释）。
本模块提供可选的 FastMCP adapter：工程组件只发布 ToolSpec，不 import
任何传输层；本模块在包可独立安装的前提下延迟 import fastmcp。

关键设计：
- ``FastMcpToolAdapter`` 实现 :class:`~engine_agent.tooling.mcp.McpToolAdapter`，
  通过 ``register_tool(spec)`` 把 ToolSpec 映射为 FastMCP ``@mcp.tool()``。
- MCP 客户端只传 payload，不传 ExecutionContext；适配器在调用时通过
  ContextVar 注入一个绑定到会话的 ExecutionContext。
- handler 返回的 TaskResult 转成 JSON 可序列化 payload 后返回给 MCP 客户端。
"""

from __future__ import annotations

from collections.abc import Mapping
from contextvars import ContextVar
import textwrap
from typing import Any, TypeAlias

from .contracts import (
    ExecutionContext,
    NullProgressSink,
    TaskResult,
    ToolSpec,
)

# MCP 客户端不会传 ExecutionContext；用 ContextVar 在调用时绑定一次。
_current_context: "ContextVar[ExecutionContext | None]" = ContextVar(
    "engine_agent_fastmcp_context",
    default=None,
)


def _build_tool_fn(input_model: type[Any], invoke) -> Any:
    """根据 pydantic 模型字段动态生成带真实参数注解的函数。

    fastmcp 4.x 通过函数签名推断参数 schema，且不支持 ``**kwargs``。
    这里用 ``exec`` 构造一个参数名/默认值/注解与 ``input_model.model_fields``
    完全一致的函数；函数体把收到的 kwargs 交给 ``invoke`` 执行。
    """

    arg_parts: list[str] = []
    call_parts: list[str] = []
    for name, field in input_model.model_fields.items():
        annotation = field.annotation
        if annotation is None:
            annotation = "Any"
        if isinstance(annotation, type):
            annotation = annotation.__name__
        elif hasattr(annotation, "__name__"):
            annotation = annotation.__name__
        else:
            annotation = "Any"

        # 默认值：必填字段无默认，可选字段带默认值
        if field.is_required():
            arg = f"{name}: {annotation}"
        else:
            default_repr = repr(field.get_default(call_default_factory=True))
            arg = f"{name}: {annotation} = {default_repr}"
        arg_parts.append(arg)
        call_parts.append(f"'{name}': {name}")

    args_src = ", ".join(arg_parts)
    call_src = ", ".join(call_parts)
    fn_src = textwrap.dedent(
        f"""\
        def tool_fn({args_src}) -> dict:
            kwargs = {{{call_src}}}
            return _invoke(kwargs)
        """
    )
    namespace: dict[str, Any] = {"_invoke": invoke}
    exec(compile(fn_src, "<fastmcp generated>", "exec"), namespace)
    return namespace["tool_fn"]


# TaskResult.data / artifacts 里可能是 Path、dataclass 等不可直接 JSON 化的值。
def _task_result_to_payload(result: TaskResult) -> dict[str, Any]:
    """把 TaskResult 转成 JSON 可序列化的 MCP 返回 payload。"""
    payload: dict[str, Any] = {
        "status": result.status.value,
        "message": result.message,
        "data": dict(result.data),
        "artifacts": dict(result.artifacts),
    }
    return payload


class FastMcpToolAdapter:
    """把 ToolSpec 注册到 FastMCP 实例的最小适配器。

    ``mcp`` 是 ``fastmcp.FastMCP`` 实例；每个 spec 注册为一个 FastMCP 工具，
    工具名沿用 ``spec.name``，参数 schema 来自 ``spec.input_model``。
    """

    def __init__(self, mcp: Any, *, session_id: str = "mcp") -> None:
        import fastmcp  # 延迟 import，保持包可独立安装

        self._mcp = mcp
        self._session_id = session_id

    def register_tool(self, spec: ToolSpec) -> None:
        input_model = spec.input_model

        def invoke(kwargs: Mapping[str, Any]) -> dict[str, Any]:
            payload = input_model.model_validate(kwargs)
            context = _current_context.get()
            if context is None:
                context = ExecutionContext(
                    session_id=self._session_id,
                    execution_id=self._session_id,
                    progress_sink=NullProgressSink(),
                )
            result: TaskResult = spec.invoke(payload, context)
            return _task_result_to_payload(result)

        tool_fn = _build_tool_fn(input_model, invoke)

        # fastmcp 4.x 的 Tool.from_function 需要真实注解与名字；直接用
        # Tool.from_function 构造 FunctionTool 再 add_tool，避免装饰器 metadata 丢失。
        from fastmcp.tools import Tool

        tool = Tool.from_function(
            tool_fn,
            name=spec.name,
            description=spec.description,
        )
        self._mcp.add_tool(tool)

    def run(self, transport: Any = None, **kwargs: Any) -> None:
        """启动 FastMCP 服务（stdio / http / sse 由 transport 决定）。"""
        self._mcp.run(transport=transport, **kwargs)


def register_specs_with_fastmcp(
    specs: list[ToolSpec],
    mcp: Any,
    *,
    session_id: str = "mcp",
) -> FastMcpToolAdapter:
    """把一组 ToolSpec 注册到 FastMCP 实例，返回 adapter。"""
    adapter = FastMcpToolAdapter(mcp, session_id=session_id)
    for spec in specs:
        adapter.register_tool(spec)
    return adapter


__all__ = [
    "FastMcpToolAdapter",
    "register_specs_with_fastmcp",
]
