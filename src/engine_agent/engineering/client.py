"""通过 Streamable HTTP 发现工程合同，向独立服务提交和接回调用。"""

import asyncio
from copy import deepcopy
from dataclasses import dataclass
from types import MappingProxyType
from uuid import uuid4

import anyio
import httpx2
from mcp import ClientSession, MCPError, types
from mcp.client.streamable_http import streamable_http_client


from engine_agent.core.results import TaskResult
from engine_agent.platform.async_loop import AsyncLoop
from engine_agent.tooling.contracts import ExecutionCancelled


class EngineeringClient:
    def __init__(self, url, token):
        self.loop_runner = AsyncLoop()
        self.url = url
        self._headers = {"Authorization": f"Bearer {token}"}
        self._lock = asyncio.Lock()
        self._transport_task = None
        self._stop = asyncio.Event()
        self._session = None

    async def _open_transport(self, ready):
        # MCP/AnyIO 的进入与退出须在同一 asyncio 任务内执行。
        try:
            async with httpx2.AsyncClient(
                headers=self._headers, trust_env=False, timeout=httpx2.Timeout(30, read=None)
            ) as http:
                async with streamable_http_client(self.url, http_client=http) as (
                    reader,
                    writer,
                    *_,
                ):
                    async with ClientSession(reader, writer) as session:
                        await session.initialize()
                        self._session = session
                        ready.set_result(session)
                        await self._stop.wait()
        except Exception as exc:
            if not ready.done():
                status_error = (
                    exc.subgroup(httpx2.HTTPStatusError)
                    if isinstance(exc, ExceptionGroup)
                    else exc if isinstance(exc, httpx2.HTTPStatusError) else None
                )
                error = ValueError if status_error is not None else ConnectionError
                ready.set_exception(error(f"工程服务连接失败: {exc}"))
        finally:
            self._session = None

    async def _connect(self):
        async with self._lock:
            if self._session is None:
                ready = asyncio.get_running_loop().create_future()
                self._stop.clear()
                self._transport_task = asyncio.create_task(self._open_transport(ready))
                await ready
            return self._session

    async def acall(self, name, args):
        session = await self._connect()
        try:
            reply = await session.call_tool(name, dict(args))
        except MCPError as exc:
            if exc.code == types.CONNECTION_CLOSED:
                async with self._lock:
                    if session is self._session:
                        await self._disconnect()
                raise ConnectionError("工程服务连接已断开") from exc
            raise ValueError(exc.message) from exc
        if reply.is_error:
            raise ValueError(
                " ".join(part.text for part in reply.content if isinstance(part, types.TextContent))
            )
        if reply.structured_content is None:
            raise ValueError(f"{name} 缺少 structuredContent")
        return reply.structured_content

    def call(self, name, args):
        return self.loop_runner.run(self.acall(name, args))

    async def _list_tools(self):
        session = await self._connect()
        page = await session.list_tools()
        tools = list(page.tools)
        while page.next_cursor:
            page = await session.list_tools(
                params=types.PaginatedRequestParams(cursor=page.next_cursor)
            )
            tools.extend(page.tools)
        return tools

    def list_tools(self):
        return self.loop_runner.run(self._list_tools())

    async def aread_resource(self, uri):
        session = await self._connect()
        return (await session.read_resource(uri)).contents

    def read_resource(self, uri):
        return self.loop_runner.run(self.aread_resource(uri))

    async def _disconnect(self):
        self._stop.set()
        if self._transport_task is not None:
            await self._transport_task

    def close(self):
        if self.loop_runner.loop.is_closed():
            return
        try:
            self.loop_runner.run(self._disconnect())
        finally:
            self.loop_runner.close()


@dataclass(frozen=True)
class RemoteTool:
    name: str
    description: str
    component: str
    specialty: str
    capability: str
    arguments_schema: dict
    source_fields: tuple
    configuration_fields: tuple


@dataclass(frozen=True)
class RemoteComponent:
    component_id: str
    capabilities: frozenset


class RemoteRegistry:
    """从服务目录绑定专家。领域输入校验与求解授权由服务执行。"""

    def __init__(self, client, tools):
        self.client = client
        self.tools = MappingProxyType(tools)
        self.components = {
            component: RemoteComponent(
                component,
                frozenset(t.capability for t in tools.values() if t.component == component),
            )
            for component in dict.fromkeys(t.component for t in tools.values())
        }

    def get(self, component, tool_name):
        return self.tools[component, tool_name]

    def query(self, *, component=None, capability=None):
        return tuple(
            t
            for t in self.tools.values()
            if (component is None or t.component == component)
            and (capability is None or t.capability == capability)
        )

    async def execute(
        self,
        spec,
        arguments,
        *,
        context,
        request_id,
        input_refs,
        constraints,
        confirm=None,
        detaching=None,
    ):
        context_id = context.metadata.get("engineering_context_id") or context.session_id
        invocation = {
            "context_id": context_id,
            "request_id": request_id,
            "arguments": arguments,
            "input_refs": input_refs,
            "constraints": {
                "turn_id": context.turn_id,
                "execution_id": context.execution_id,
                "defer_confirmation": True,
                **constraints,
            },
        }

        async def connected_call(name, args):
            reported = False
            while True:
                try:
                    return await self.client.acall(name, args)
                except (
                    httpx2.TransportError,
                    OSError,
                    anyio.BrokenResourceError,
                    anyio.EndOfStream,
                ):
                    if not reported:
                        context.report(
                            stage="engineering_connection", message="工程服务连接中断，等待重连"
                        )
                        reported = True
                    context.check_cancelled()
                    await asyncio.sleep(1)

        context.check_cancelled()
        call = await connected_call(spec.name, invocation)
        key = {"context_id": context_id, "call_id": call["call_id"]}
        cursor = context.metadata.get("engineering_cursors", {}).get(key["call_id"], 0)
        try:
            context.report(stage="engineering_call", request_id=request_id, **key, cursor=cursor)
            while True:
                if call["state"] == "awaiting_confirmation":
                    if confirm is None:
                        return TaskResult("waiting_for_user", "工程调用等待求解授权", data=call)
                    approved = confirm(call)
                    call = await connected_call("host_confirm", {**key, "approved": approved})
                batch = await connected_call("call_events", {**key, "after": cursor})
                for event in batch["events"]:
                    cursor = event["cursor"]
                    progress = dict(event["payload"])
                    progress.setdefault("event_id", f"{key['call_id']}:{cursor}")
                    progress.update(call_id=key["call_id"], cursor=cursor)
                    context.report(**progress)
                if call["state"] not in {"queued", "running", "awaiting_confirmation"}:
                    if call.get("result") is None:
                        return TaskResult("error", f"工程调用{call['state']}", data=call)
                    return TaskResult(**call["result"])
                context.check_cancelled()
                await asyncio.sleep(0.4)
                call = await connected_call("call_get", key)
        except ExecutionCancelled as exc:
            if detaching and detaching():
                raise
            # 用户取消后续编排；已经运行的阶段仍在服务端结束并返回已有产物。
            current = await self.client.acall("call_cancel", key)
            while current["state"] == "running":
                if detaching and detaching():
                    raise
                await asyncio.sleep(0.4)
                current = await self.client.acall("call_get", key)
            if current.get("result"):
                exc.completed_result = TaskResult(**current["result"])
            raise

    def invoke(self, component, tool_name, payload, context):
        spec = self.get(component, tool_name)
        return self.client.loop_runner.run(
            self.execute(
                spec,
                dict(payload),
                context=context,
                request_id=context.metadata.get("tool_call_id") or uuid4().hex,
                input_refs=context.metadata.get("input_refs", {}),
                constraints={"allow_solver": context.metadata.get("allow_solver", True)},
            )
        )


def build_remote_registry(client):
    tools = {}
    for item in client.list_tools():
        metadata = (item.meta or {}).get("engine_agent", {})
        if "component" not in metadata:
            continue
        if metadata["contract_version"] != 1:
            raise ValueError(f"工程工具合同版本不兼容: {item.name}")
        envelope = item.input_schema
        schema = deepcopy(envelope["properties"]["arguments"])
        if "$defs" in envelope:
            schema["$defs"] = envelope["$defs"]
        spec = RemoteTool(
            item.name,
            item.description or item.name,
            metadata["component"],
            metadata["specialty"],
            metadata["capability"],
            schema,
            tuple(metadata["source_fields"]),
            tuple(metadata["configuration_fields"]),
        )
        tools[spec.component, spec.name] = spec
    if not tools:
        raise ValueError("工程服务没有发布领域工具目录")
    return RemoteRegistry(client, tools)
