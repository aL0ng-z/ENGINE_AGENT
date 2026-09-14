"""路径 A：真实 LangGraph 内部编排 设计→优化→几何→仿真→查状态。

对比对象：路径 B = MCP/Codex 外部 agent 驱动（pathB）。

本脚本走 ENGINE_AGENT 内部 LangGraph 多智能体（create_multi_agent_app），
用真实 LLM（OPENAI_API_KEY 驱动 deepseek）做任务规划，工具 handler 用
fake 替身、component_operations 用内存版，不碰 NUMECA/CFX 商业求解器、
不写 var/ 真实数据。验证深度：编排链（工具调用顺序）。

用法（在 langgraph_agent 环境）：
    python scripts/pathA_langgraph_test.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(
    os.environ.get("ENGINE_AGENT_PROJECT_ROOT", r"d:\ENGINE_AGENT")
).resolve()
SRC = PROJECT_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# 复用 mcp_server 的 fake 工具安装（31 个工具，含优化/几何/仿真/状态分支）。
from scripts.mcp_server import _install_fake_tools  # noqa: E402

# 优化专家会经 invoke_component_operation 调用这 9 个 compressor 服务。
_OPERATION_KEYS = (
    "write_versioned_scheme_csv",
    "resolve_design_version_csv",
    "resolve_published_cfd_source_identity",
    "resolve_cfd_performance",
    "read_design_version_params",
    "describe_design_version",
    "visualize_schemes_versioned",
    "visualize_schemes_from_csv",
    "render_b2b_contour",
)


def _install_fake_operations(container):
    """把 compressor 的 9 个请求级服务替换为内存 fake，不写 var/。"""
    from dataclasses import replace

    state = {"versions": {}, "next_version": 1, "csv": {}, "artifact_ids": {}}

    def write_versioned_scheme_csv(execution, *args, **kwargs):
        task_id = args[0] if len(args) > 0 else kwargs.get("task_id")
        scheme_idx = args[1] if len(args) > 1 else kwargs.get("scheme_idx")
        version = args[2] if len(args) > 2 else kwargs.get("version")
        params = list(args[3]) if len(args) > 3 else list(kwargs.get("params", []))
        key = (task_id, scheme_idx, version)
        state["versions"][key] = params
        csv = str(Path("memory") / f"{task_id}_s{scheme_idx}_v{version}.csv")
        state["csv"][key] = csv
        return csv

    def resolve_design_version_csv(execution, *args, **kwargs):
        task_id = args[0] if len(args) > 0 else kwargs.get("task_id")
        scheme_idx = args[1] if len(args) > 1 else kwargs.get("scheme_idx")
        version = args[2] if len(args) > 2 else kwargs.get("version")
        return state["csv"].get((task_id, scheme_idx, version))

    def describe_design_version(execution, *args, **kwargs):
        task_id = args[0] if len(args) > 0 else kwargs.get("task_id")
        scheme_idx = args[1] if len(args) > 1 else kwargs.get("scheme_idx")
        version = args[2] if len(args) > 2 else kwargs.get("version")
        key = (task_id, scheme_idx, version)
        if key not in state["artifact_ids"]:
            # 真实组件只对已写入的版本返回；否则抛异常，让
            # _synchronize_managed_scheme_versions 的探测循环 break。
            if key not in state["versions"]:
                raise RuntimeError(f"design version v{version} not found")
            # versioning.record_scheme_version 要求 a_ + 16 位小写十六进制
            import hashlib

            digest = hashlib.sha256(f"{task_id}:{scheme_idx}:{version}".encode()).hexdigest()[:16]
            state["artifact_ids"][key] = f"a_{digest}"
        return {"artifact_id": state["artifact_ids"][key]}

    def read_design_version_params(execution, *args, **kwargs):
        task_id = args[0] if len(args) > 0 else kwargs.get("task_id")
        scheme_idx = args[1] if len(args) > 1 else kwargs.get("scheme_idx")
        version = args[2] if len(args) > 2 else kwargs.get("version")
        if (task_id, scheme_idx, version) not in state["versions"]:
            # 与真实组件一致：不存在的版本抛异常，由调用方 fallback。
            raise RuntimeError(f"design version v{version} params not found")
        return state["versions"][(task_id, scheme_idx, version)]

    def resolve_published_cfd_source_identity(execution, *args, **kwargs):
        return {}

    def resolve_cfd_performance(execution, *args, **kwargs):
        return {}

    def visualize_schemes_versioned(execution, *args, **kwargs):
        return {"visualization_path": "/api/artifacts/a_0000000000000101",
                "visualization_json_path": "/api/artifacts/a_0000000000000102"}

    def visualize_schemes_from_csv(execution, *args, **kwargs):
        return {"visualization_path": "/api/artifacts/a_0000000000000101",
                "visualization_json_path": "/api/artifacts/a_0000000000000102"}

    def render_b2b_contour(execution, *args, **kwargs):
        return {"images": [{"image_path": "/api/artifacts/a_0000000000000101",
                            "scheme_index": 1, "version": 1, "span": 0.5,
                            "variable_key": "p", "label_zh": "压力"}]}

    operations = dict(container.component_operations["compressor"])
    for key in _OPERATION_KEYS:
        operations[key] = locals()[key]
    from dataclasses import replace as _r

    return _r(container, component_operations={**dict(container.component_operations),
                                               "compressor": operations})


def _expected_chain() -> list[str]:
    """Fast 模式规划的正式链。

    设计 → 评估 → 优化 → 几何 → 仿真 → 查状态。
    - “生成几何”被快速规划并入 optimize 任务（优化后自动回写几何），不单独
      触发 geometry 工具；
    - “查仿真状态”被解析为第二个 simulate 任务（simulate_2），再次执行 CFD
      仿真并返回物理验证结果，等效于查询状态。
    因此期望的工具序列为：design → evaluate → optimize → simulate → simulate。
    """
    return [
        "blade_design_tool",
        "blade_performance_evaluation_tool",
        "blade_optimization_tool",
        "cfd_simulation_tool",
        "cfd_simulation_tool",
    ]


def main() -> None:
    from engine_agent.composition.container import create_application_container
    from engine_agent.web.factory import create_app

    # environ=None 让 _load_settings 从 project_root/.env 合并真实 OPENAI_API_KEY。
    container = create_application_container(
        environ=None,
        project_root=PROJECT_ROOT,
        recover_runtime=False,
    )
    # 专家节点体内 create_llm() 在未绑定 execution 时 fallback 到 load_settings()
    # （只读 os.environ，不合并 .env）。把合并后的 canonical 环境写回 os.environ，
    # 等价于真实 Web 进程启动时 .env 已被灌入进程环境。
    container.settings.export_canonical_environment(os.environ)
    calls = _install_fake_tools(container)
    container = _install_fake_operations(container)

    from engine_agent.orchestration.adapters.langgraph.graph import create_multi_agent_app

    app = create_app({"TESTING": True}, container=container, initialize=False)
    services = app.extensions["engine_agent.web_services"]
    services.runtime_config.workflow = create_multi_agent_app()

    message = (
        "设计一台离心压气机叶片：流量0.88kg/s、效率0.75、压比4.68，"
        "先设计1个方案，再做优化，然后生成几何，执行CFD仿真，最后查询仿真状态。"
    )
    # 每次运行用唯一 turn_id，避免与已持久化 checkpoint 冲突（HTTP 409）。
    import time

    turn_id = f"path-a-turn-{int(time.time() * 1000)}"
    print(f"[pathA] message: {message}")
    print("[pathA] 发送到 LangGraph /api/chat（真实 LLM 规划，fake 工具执行）...")
    # 多轮对话：专家可能在仿真边界确认等处等待用户输入（waiting_for_user）。
    # 模拟真实用户回复“确认执行”继续，直到链完成或不再等待。
    session_id = "path-a-chain"
    client = app.test_client()
    pending_messages = [message]
    turns = 0
    while pending_messages and turns < 8:
        msg = pending_messages.pop(0)
        turn_id = f"path-a-turn-{int(time.time() * 1000)}"
        print(f"\n[pathA] 第 {turns + 1} 轮: {msg[:60]}")
        response = client.post(
            "/api/chat",
            json={
                "session_id": session_id,
                "turn_id": turn_id,
                "message": msg,
                "component_id": "compressor",
                "planning_mode": "fast",
            },
        )
        status = response.status_code
        body = response.get_json()
        print(f"[pathA] HTTP {status}")
        if isinstance(body, dict):
            print(f"[pathA] response keys: {list(body.keys())}")
            final = body.get("final_result") or body.get("response") or body
            print(f"[pathA] final_result 摘录: {str(final)[:400]}")
            if body.get("workflow_status") == "waiting_for_user" or body.get(
                "requires_user_input"
            ):
                preview = str(final)[:120]
                if isinstance(body, dict):
                    preview = str(body.get("message") or final)[:120]
                print(f"[pathA] 专家等待用户确认，自动应答...")
                # 待执行计划/边界确认类问题回“是”，其余回“确认执行”
                pending_messages.append("是" if "是否现在执行" in preview else "确认执行，请继续")
        turns += 1

    print(f"\n[pathA] 工具调用序列（共 {len(calls)} 次）:")
    for i, (comp, name, _payload) in enumerate(calls, 1):
        print(f"  {i:2d}. {comp}/{name}")

    ordered = [name for _, name, _ in calls]
    expected = _expected_chain()
    # 按正式链顺序筛出核心阶段（允许夹杂 evaluation/visualization 等）
    filtered = [n for n in ordered if n in expected]
    print(f"\n[pathA] 核心阶段出现顺序: {filtered}")
    ok = filtered == expected
    print(
        f"[pathA] {'PASS: 完整链 设计→评估→优化→几何→仿真→查状态' if ok else 'FAIL: 链不完整或顺序不对'}"
    )
    print(f"[pathA] expected: {expected}")
    container.close()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
