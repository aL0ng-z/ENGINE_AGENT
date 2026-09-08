"""无请求 scope 的旧节点调用适配；正式 Web 请求始终使用绑定的工具入口。"""

from engine_agent.core.immutable import thaw
from engine_agent.engineering.compressor.tool_support import payload_to_task_result


class LegacyToolInvoker:
    def __init__(self, invoke, state):
        self._invoke = invoke
        self._state = state

    def invoke(self, component, tool_name, payload, *, scope):
        return payload_to_task_result(
            self._invoke(component, tool_name, thaw(payload), self._state)
        )
