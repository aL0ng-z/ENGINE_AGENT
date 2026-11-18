"""FastMCP 服务端工具适配与协议原生求解确认。"""

import asyncio
import json
from typing import Any, Literal

from fastmcp.server.dependencies import get_context
from fastmcp.tools import Tool, ToolResult
from fastmcp.tools.base import InputRequiredToolResult
from mcp import types
from pydantic import BaseModel, PrivateAttr

from engine_agent.engineering.catalog import input_schema, metadata


class EngineeringResult(BaseModel):
    status: Literal[
        "pending", "running", "success", "partial", "error", "stopped", "waiting_for_user"
    ]
    message: str
    data: dict[str, Any]
    artifacts: dict[str, str]


class CallEnvelope(BaseModel):
    context_id: str
    call_id: str
    state: Literal[
        "queued",
        "running",
        "awaiting_confirmation",
        "succeeded",
        "failed",
        "partial",
        "stopped",
        "interrupted",
    ]
    run_ids: list[str]
    result: EngineeringResult | None
    resolved_inputs: dict[str, Any] | None = None


class EngineeringTool(Tool):
    _service = PrivateAttr()

    @classmethod
    def from_spec(cls, spec, service):
        meta = metadata(spec)
        tool = cls(
            name=spec.name,
            description=spec.description,
            parameters=input_schema(spec, meta),
            meta={"engine_agent": meta},
            output_schema=CallEnvelope.model_json_schema(),
        )
        tool._service = service
        return tool

    async def run(self, arguments):
        record = await asyncio.to_thread(self._service.submit, self.name, **arguments)
        if record["state"] == "awaiting_confirmation" and not (
            arguments.get("constraints") or {}
        ).get("defer_confirmation"):
            ctx = get_context()
            capabilities = ctx.session.client_capabilities
            confirmation = (ctx.input_responses or {}).get("solver")
            if ctx.request_state == record["call_id"] and isinstance(
                confirmation, types.ElicitResult
            ):
                approved = (
                    confirmation.action == "accept"
                    and (confirmation.content or {}).get("approved") is True
                )
                record = self._service.confirm(record["context_id"], record["call_id"], approved)
            elif capabilities and capabilities.elicitation is not None:
                message = f"允许 {self.name} 启动求解？\n" + json.dumps(
                    record["resolved_inputs"], ensure_ascii=False
                )
                if ctx._is_modern_protocol():
                    request = types.ElicitRequest(
                        params=types.ElicitRequestFormParams(
                            message=message,
                            requested_schema={
                                "type": "object",
                                "properties": {"approved": {"type": "boolean"}},
                                "required": ["approved"],
                            },
                        )
                    )
                    return InputRequiredToolResult(
                        types.InputRequiredResult(
                            input_requests={"solver": request}, request_state=record["call_id"]
                        )
                    )
                answer = await ctx.elicit(message, bool)
                record = self._service.confirm(
                    record["context_id"],
                    record["call_id"],
                    answer.action == "accept" and answer.data is True,
                )
        return ToolResult(
            content=(record.get("result") or {}).get("message") or record["state"],
            structured_content=record,
        )
