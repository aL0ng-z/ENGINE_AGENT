"""Serializable, thread-safe conversational session model."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import os
import threading
from typing import Any, Dict, List, Optional

from ._utils import MEMORY_SCHEMA_VERSION
from ._utils import ensure_message_id as _ensure_message_id
from ._utils import migrate_legacy_param_keys as _migrate_legacy_param_keys
from ._utils import safe_fmt as _safe_fmt
from ._utils import synchronized
from .versioning import VersioningMixin
from ..state import CHARACTERISTIC_CONFIG_DEFAULTS


def _stamp_legacy_message_ids(history: list[dict]) -> None:
    """Stamp deterministic legacy ``message_id`` values on old loaded messages."""

    for index, message in enumerate(history):
        if isinstance(message, dict):
            _ensure_message_id(message, index=index)


class ConversationMemory(VersioningMixin):
    """
    对话记忆管理器

    存储结构：
    - conversation_history: 对话历史（用户输入 + 助手回复）
    - task_executions: 任务执行记录（设计/评估/优化/可视化/仿真）
    - current_state: 当前状态快照（最新的参数和结果）

    新增版本管理能力：
    - design_tasks: 设计任务历史（每次设计生成一个task_id）
    - scheme_versions: 方案版本记录（支持参数修改后的版本追踪）
    - simulation_config: 仿真配置参数
    - simulation_results: 仿真结果（带版本）
    """

    def __init__(self):
        """初始化记忆管理器"""
        self._lock = threading.RLock()
        self.conversation_history: List[Dict[str, Any]] = []
        self.task_executions: List[Dict[str, Any]] = []
        self.current_state: Dict[str, Any] = {
            # ==================== 原有字段（保持兼容）====================
            "performance_targets": None,  # 用户设定的性能目标
            "design_params": None,  # 当前设计参数（保持兼容）
            "design_schemes": None,  # 设计方案列表（保持兼容）
            "evaluation_results": None,  # 评估结果
            "optimization_result": None,  # 优化结果
            "selected_optimization_output": None,  # 下游必须显式消费的综合最优版本
            "visualization_info": None,  # 可视化信息
            # ==================== 新增：设计任务管理 ====================
            "design_tasks": {},  # 设计任务历史 {task_id: {...}}
            "active_task_id": None,  # 当前活跃的设计任务ID
            "active_design_ref": None,  # 当前活动 task/scheme/version 制品引用
            "selected_scheme_indices": [],  # 最近一次明确选择的方案
            "performance_by_scheme": {},  # 最近评估结果（按真实方案编号）
            # ==================== 新增：方案版本管理 ====================
            "scheme_versions": {},  # 方案版本记录 {"task_id::scheme_idx": {...}}
            # ==================== 新增：仿真配置和结果 ====================
            "simulation_config": {
                "cfd": {"outlet_pressure": 6000.0},
                "structural": {
                    "rotation_speed": 22080,
                    "density": 7850,
                    "youngs_modulus": 2.1e11,
                    "poisson_ratio": 0.3,
                },
                "characteristic": deepcopy(CHARACTERISTIC_CONFIG_DEFAULTS),
            },
            "simulation_results": {},  # 仿真结果 {"task_id::scheme_idx::version::type": {...}}
            "pending_recalculation": {},  # 待重新计算的任务 {"cfd": True, "structural": True}
            # ==================== 新增：特性线计算结果 ====================
            # {"task_id::scheme{X}_v{Y}": {speed_results, surge_margin, ...}}
            "characteristic_results": {},
            # ==================== 新增：性能对比汇总 ====================
            # {"task_id::scheme{X}_v{Y}": {ml_prediction, cfd_result, characteristic, structural}}
            "performance_comparison": {},
            # ==================== 新增：Token 消耗统计 ====================
            "token_usage": {
                "total": {"input": 0, "output": 0, "total": 0},
                "by_agent": {},  # {"coordinator": {"input": x, "output": y, "total": z, "calls": n}, ...}
                "by_task": {},  # {"task_planning": {...}, "design_1": {...}, ...}
                "call_log": [],  # [{timestamp, caller, task, input, output, total}, ...]
            },
        }
        self.session_start_time = datetime.now()

        # ==================== 新增：可视化历史记录 ====================
        self.visualization_history: List[Dict[str, Any]] = []  # 本次会话的可视化结果列表

    # ==================== Token 消耗统计 ====================

    @synchronized
    def record_token_usage(
        self, input_tokens: int, output_tokens: int, caller: str = "unknown", task_label: str = ""
    ):
        """
        记录一次 LLM 调用的 token 消耗

        Args:
            input_tokens: 输入 token 数
            output_tokens: 输出 token 数
            caller: 调用者标识（agent 名称，如 "coordinator", "design_expert"）
            task_label: 任务标签（如 "task_planning", "intent_analysis"）
        """
        total_tokens = input_tokens + output_tokens
        usage = self.current_state.get("token_usage")
        if not usage:
            usage = {
                "total": {"input": 0, "output": 0, "total": 0},
                "by_agent": {},
                "by_task": {},
                "call_log": [],
            }
            self.current_state["token_usage"] = usage

        # 累加全局总量
        usage["total"]["input"] += input_tokens
        usage["total"]["output"] += output_tokens
        usage["total"]["total"] += total_tokens

        # 按 agent 累加
        if caller not in usage["by_agent"]:
            usage["by_agent"][caller] = {"input": 0, "output": 0, "total": 0, "calls": 0}
        agent_usage = usage["by_agent"][caller]
        agent_usage["input"] += input_tokens
        agent_usage["output"] += output_tokens
        agent_usage["total"] += total_tokens
        agent_usage["calls"] += 1

        # 按 task 累加
        if task_label:
            if task_label not in usage["by_task"]:
                usage["by_task"][task_label] = {"input": 0, "output": 0, "total": 0, "calls": 0}
            task_usage = usage["by_task"][task_label]
            task_usage["input"] += input_tokens
            task_usage["output"] += output_tokens
            task_usage["total"] += total_tokens
            task_usage["calls"] += 1

        # 记录调用日志（保留最近 200 条，避免 session 文件过大）
        usage["call_log"].append(
            {
                "timestamp": datetime.now().isoformat(),
                "caller": caller,
                "task": task_label,
                "input": input_tokens,
                "output": output_tokens,
                "total": total_tokens,
            }
        )
        if len(usage["call_log"]) > 200:
            usage["call_log"] = usage["call_log"][-200:]

    def get_token_summary(self) -> dict:
        """获取 token 消耗摘要"""
        usage = self.current_state.get("token_usage", {})
        return {
            "total": usage.get("total", {"input": 0, "output": 0, "total": 0}),
            "by_agent": usage.get("by_agent", {}),
            "by_task": usage.get("by_task", {}),
        }

    # ==================== 对话历史管理 ====================

    @synchronized
    def add_user_message(self, content: str, turn_id: Optional[str] = None):
        """添加用户消息到对话历史"""
        message = {"role": "user", "content": content, "timestamp": datetime.now().isoformat()}
        if turn_id is not None:
            message["turn_id"] = turn_id
        _ensure_message_id(message)
        self.conversation_history.append(message)

    @synchronized
    def add_assistant_message(self, content: str, turn_id: Optional[str] = None):
        """添加助手消息到对话历史"""
        message = {
            "role": "assistant",
            "content": content,
            "timestamp": datetime.now().isoformat(),
        }
        if turn_id is not None:
            message["turn_id"] = turn_id
        _ensure_message_id(message)
        self.conversation_history.append(message)

    @synchronized
    def add_system_event(
        self,
        event_type: str,
        details: str,
        turn_id: Optional[str] = None,
    ):
        """添加系统事件（如任务路由、意图识别等）"""
        message = {
            "role": "system",
            "event_type": event_type,
            "content": details,
            "timestamp": datetime.now().isoformat(),
        }
        if turn_id is not None:
            message["turn_id"] = turn_id
        _ensure_message_id(message)
        self.conversation_history.append(message)

    @synchronized
    def add_agent_update(
        self,
        content: str,
        presentation_type: str = "info",
        turn_id: Optional[str] = None,
    ):
        """记录可恢复但不进入模型上下文的高层执行动态。"""

        allowed_types = {"info", "success", "warning", "dispatch", "plan"}
        safe_type = presentation_type if presentation_type in allowed_types else "info"
        message = {
            "role": "system",
            "event_type": "agent_update",
            "presentation_type": safe_type,
            "content": str(content),
            "timestamp": datetime.now().isoformat(),
        }
        if turn_id is not None:
            message["turn_id"] = turn_id
        _ensure_message_id(message)
        self.conversation_history.append(message)

    # ==================== 设计任务管理（新增）====================

    @synchronized
    def record_design_task(
        self,
        performance_targets: Dict[str, float],
        generated_schemes: List[Dict[str, Any]],
        top_k: int,
        batch_size: int,
        timesteps: int,
        csv_path: Optional[str] = None,
        task_id: Optional[str] = None,
        scheme_csv_paths: Optional[Dict[int, str]] = None,
        design_ref: Optional[Dict[str, Any]] = None,
        source: str = "design",
        turn_id: Optional[str] = None,
    ):
        """记录设计任务的执行"""
        # 更新当前状态（保持兼容）
        self.current_state["performance_targets"] = performance_targets
        self.current_state["design_schemes"] = generated_schemes

        # 如果提供了task_id，注册设计任务
        if task_id:
            self.register_design_task(
                task_id=task_id,
                targets=performance_targets,
                scheme_count=len(generated_schemes),
                csv_path=csv_path,
                config={"top_k": top_k, "batch_size": batch_size, "timesteps": timesteps},
                scheme_csv_paths=scheme_csv_paths,
                design_ref=design_ref,
                source=source,
            )

        # 构建任务执行记录
        execution_record = {
            "task_type": "design",
            "timestamp": datetime.now().isoformat(),
            "request": {
                "performance_targets": performance_targets,
                "top_k": top_k,
                "batch_size": batch_size,
                "timesteps": timesteps,
            },
            "result": {
                "num_schemes": len(generated_schemes),
                "schemes_summary": self._summarize_schemes(generated_schemes),
                "csv_path": csv_path,
                "task_id": task_id,
            },
        }
        if turn_id is not None:
            execution_record["turn_id"] = turn_id
        self.task_executions.append(execution_record)

        # 添加到对话历史
        self.add_system_event(
            "task_completed",
            f"设计任务完成：根据目标（流量={performance_targets.get('flow_rate')}, "
            f"效率={performance_targets.get('efficiency')}, "
            f"压比={performance_targets.get('pressure_ratio')}）生成了 {len(generated_schemes)} 个设计方案",
            turn_id=turn_id,
        )

    @synchronized
    def record_evaluation_task(
        self,
        scheme_indices: List[int],
        evaluation_results: Dict[int, Dict[str, Any]],
        task_id: str = None,
        versions: Dict[int, int] = None,
        turn_id: Optional[str] = None,
    ):
        """记录评估任务的执行"""
        # 更新当前状态
        self.current_state["evaluation_results"] = evaluation_results

        # 构建任务执行记录
        execution_record = {
            "task_type": "evaluate",
            "timestamp": datetime.now().isoformat(),
            "request": {"scheme_indices": scheme_indices, "task_id": task_id, "versions": versions},
            "result": {"evaluations": evaluation_results},
        }
        if turn_id is not None:
            execution_record["turn_id"] = turn_id
        self.task_executions.append(execution_record)

        # 构建摘要
        summary_parts = []
        for idx, result in evaluation_results.items():
            perf = result.get("performance", {})
            v_info = f"v{versions.get(idx, 1)}" if versions else ""
            summary_parts.append(
                f"方案{idx}{v_info}: 流量={perf.get('flow_rate', 'N/A')}, "
                f"效率={perf.get('efficiency', 'N/A')}, "
                f"压比={perf.get('pressure_ratio', 'N/A')}"
            )

        self.add_system_event(
            "task_completed",
            f"评估任务完成：评估了 {len(scheme_indices)} 个方案\n" + "\n".join(summary_parts),
            turn_id=turn_id,
        )

    @synchronized
    def record_optimization_task(
        self,
        scheme_index: int,
        optimization_config: Dict[str, Any],
        optimization_result: Dict[str, Any],
        turn_id: Optional[str] = None,
    ):
        """记录优化任务的执行"""
        # 更新当前状态
        self.current_state["optimization_result"] = {
            "scheme_index": scheme_index,
            "config": optimization_config,
            "result": optimization_result,
        }

        # 构建任务执行记录
        execution_record = {
            "task_type": "optimize",
            "timestamp": datetime.now().isoformat(),
            "request": {"scheme_index": scheme_index, "config": optimization_config},
            "result": optimization_result,
        }
        if turn_id is not None:
            execution_record["turn_id"] = turn_id
        self.task_executions.append(execution_record)

        # 构建摘要
        improvement = optimization_result.get("improvement", {})
        primary_obj = optimization_config.get("primary_objective", "efficiency")
        obj_names = {"efficiency": "效率", "flow": "流量", "pressure_ratio": "压比"}

        primary_change = improvement.get(primary_obj, {}).get("percent", 0)

        self.add_system_event(
            "task_completed",
            f"优化任务完成：对方案{scheme_index}进行{obj_names.get(primary_obj, primary_obj)}优化，"
            f"迭代{optimization_config.get('iterations', 'N/A')}轮，"
            f"{obj_names.get(primary_obj, primary_obj)}变化{primary_change:+.2f}%",
            turn_id=turn_id,
        )

    @synchronized
    def record_visualization_task(
        self,
        scheme_indices: List[int],
        visualization_paths: List[Dict[str, str]],
        turn_id: Optional[str] = None,
    ):
        """记录可视化任务的执行"""
        # 更新当前状态
        self.current_state["visualization_info"] = {
            "scheme_indices": scheme_indices,
            "paths": visualization_paths,
        }

        # 构建任务执行记录
        execution_record = {
            "task_type": "visualize",
            "timestamp": datetime.now().isoformat(),
            "request": {"scheme_indices": scheme_indices},
            "result": {"num_images": len(visualization_paths), "paths": visualization_paths},
        }
        if turn_id is not None:
            execution_record["turn_id"] = turn_id
        self.task_executions.append(execution_record)

        self.add_system_event(
            "task_completed",
            f"可视化任务完成：生成了 {len(visualization_paths)} 个方案的3D可视化图像",
            turn_id=turn_id,
        )

    # ==================== 可视化历史管理（新增）====================

    @synchronized
    def add_visualization_result(
        self,
        viz_type: str,
        artifact_id: str,
        scheme_index: int = 1,
        version: int = 1,
        task_id: str = "",
        label: str = None,
        visualization_url: str = None,
        run_id: str = "",
        viewer_status: str = "ready",
        retryable: bool = False,
    ):
        """
        添加可视化结果到历史记录

        每次完成 CFD 流场可视化或结构强度可视化时调用

        Args:
            viz_type: 可视化类型 ("cfd" 或 "structural")
            artifact_id: 目录型 Artifact ID
            scheme_index: 方案索引
            version: 方案版本
            task_id: 设计任务ID
            label: 显示标签（可选，自动生成）
        """
        # 自动生成标签（英文版，用于可视化页面）
        if label is None:
            type_name = "CFD Flow" if viz_type == "cfd" else "Structural"
            label = f"Scheme {scheme_index} v{version} ({type_name})"

        record = {
            "type": viz_type,
            "artifact_id": artifact_id,
            "visualization_url": visualization_url,
            "run_id": run_id,
            "viewer_status": viewer_status,
            "retryable": bool(retryable),
            "label": label,
            "scheme_index": scheme_index,
            "version": version,
            "task_id": task_id,
            "timestamp": datetime.now().isoformat(),
        }

        for index, existing in enumerate(self.visualization_history):
            if existing.get("artifact_id") == artifact_id:
                self.visualization_history[index] = {**existing, **record}
                print(f"[Memory] Updated visualization: {label}")
                return
        self.visualization_history.append(record)
        print(f"[Memory] Recorded visualization: {label}")

    def get_visualization_history(self) -> List[Dict[str, Any]]:
        """
        获取本次会话的可视化历史记录

        Returns:
            可视化结果列表，按时间倒序排列
        """
        # 按时间戳倒序返回（最新的在前）
        return sorted(
            self.visualization_history, key=lambda x: x.get("timestamp", ""), reverse=True
        )

    @synchronized
    def clear_visualization_history(self):
        """清空可视化历史记录（会话重置时调用）"""
        self.visualization_history = []
        print("[Memory] 可视化历史已清空")

    # ==================== 上下文生成 ====================

    def generate_context_for_llm(
        self,
        max_history_turns: int = 20,
        max_task_records: int = 20,
        max_context_chars: int = 80000,
    ) -> str:
        """
        生成供 LLM 理解的上下文摘要

        Args:
            max_history_turns: 最多包含多少轮对话历史
            max_task_records: 最多包含多少条最近任务记录
            max_context_chars: 上下文字符硬上限，防止长会话无限增长

        Returns:
            格式化的上下文字符串
        """
        if max_history_turns < 0 or max_task_records < 0:
            raise ValueError("历史记录数量上限不能为负数")
        if max_context_chars < 256:
            raise ValueError("max_context_chars 不能小于 256")

        context_parts = []

        # 1. 当前状态摘要
        context_parts.append(self._generate_state_summary())

        # 2. 跨方案性能对比表（如果有多维度数据）
        comparison_summary = self._generate_comparison_summary()
        if comparison_summary:
            context_parts.append(comparison_summary)

        # 3. 任务执行历史
        if self.task_executions:
            context_parts.append(self._generate_task_history(max_task_records))

        # 4. 最近对话历史
        context_parts.append(self._generate_conversation_history(max_history_turns))

        context = "\n\n".join(filter(None, context_parts))
        if len(context) > max_context_chars:
            marker = "\n\n[上下文过长，中间内容已截断]\n\n"
            available = max_context_chars - len(marker)
            head_size = int(available * 0.7)
            tail_size = available - head_size
            context = context[:head_size] + marker + context[-tail_size:]
        return context

    def _generate_state_summary(self) -> str:
        """生成当前状态摘要"""
        parts = ["## 当前会话状态"]

        # 设计任务概览（新增）
        design_tasks = self.current_state.get("design_tasks", {})
        active_id = self.get_active_task_id()
        if design_tasks:
            parts.append(f"\n### 设计任务概览（共{len(design_tasks)}个）")
            for task_id, task in sorted(
                design_tasks.items(), key=lambda x: x[1].get("timestamp", ""), reverse=True
            )[:3]:
                is_active = "【当前】" if task_id == active_id else ""
                targets = task.get("targets", {})
                parts.append(
                    f"- {is_active}{task_id}: "
                    f"流量={targets.get('flow_rate')}, 效率={targets.get('efficiency')}, "
                    f"压比={targets.get('pressure_ratio')}, 共{task.get('scheme_count')}个方案"
                )

        # 方案版本状态（包含参数变化详情）
        scheme_versions = self.current_state.get("scheme_versions", {})
        if scheme_versions and active_id:
            modified_schemes = []
            param_diffs = []
            for key, info in scheme_versions.items():
                if key.startswith(active_id) and info.get("current_version", 1) > 1:
                    scheme_idx_str = key.split("::")[-1]
                    scheme_idx = int(scheme_idx_str)
                    current_ver = info["current_version"]
                    modified_schemes.append(f"方案{scheme_idx}(v{current_ver})")

                    # 读取v1和当前版本的参数，生成变化详情
                    try:
                        params_v1 = self.get_versioned_params_from_csv(active_id, scheme_idx, 1)
                        params_latest = self.get_versioned_params_from_csv(
                            active_id, scheme_idx, current_ver
                        )
                        if params_v1 and params_latest:
                            diff_text = self._format_param_diff_from_csv(params_v1, params_latest)
                            param_diffs.append(
                                f"\n**方案{scheme_idx} 参数变化（v1 → v{current_ver}）：**\n{diff_text}"
                            )
                        else:
                            # 尝试从版本记录的params字段获取
                            for v_record in info.get("versions", []):
                                if v_record.get("version") == current_ver and v_record.get(
                                    "params"
                                ):
                                    param_diffs.append(
                                        f"\n**方案{scheme_idx} 已更新至v{current_ver}**"
                                        f"（修改内容: {v_record.get('modification', '未记录')}）"
                                    )
                                    break
                    except Exception as e:
                        print(f"[Memory] 读取方案{scheme_idx}版本参数失败: {e}")

            if modified_schemes:
                parts.append(f"\n### 已修改的方案（优化/参数调整历史）")
                parts.append(f"当前任务中有参数修改的方案: {', '.join(modified_schemes)}")
                for diff in param_diffs:
                    parts.append(diff)

        # 性能目标
        targets = self.current_state.get("performance_targets")
        if targets:
            parts.append(f"\n### 用户设定的性能目标")
            parts.append(f"- 流量: {targets.get('flow_rate', 'N/A')} kg/s")
            parts.append(f"- 效率: {targets.get('efficiency', 'N/A')}")
            parts.append(f"- 压比: {targets.get('pressure_ratio', 'N/A')}")

        # 设计方案（包含完整21维参数，显示初始值和当前版本值）
        schemes = self.current_state.get("design_schemes")
        if schemes:
            parts.append(f"\n### 已生成的设计方案")
            parts.append(f"共 {len(schemes)} 个方案")
            for i, scheme in enumerate(schemes[:5], 1):  # 最多显示5个
                # 检查该方案是否有更新版本
                scheme_key = f"{active_id}::{i}" if active_id else ""
                version_info = scheme_versions.get(scheme_key, {}) if scheme_versions else {}
                current_ver = version_info.get("current_version", 1)

                if current_ver > 1:
                    parts.append(f"\n**方案{i}的21维叶片参数（初始 v1）：**")
                else:
                    parts.append(f"\n**方案{i}的21维叶片参数：**")
                # 完整输出21维参数，按叶根/叶中/叶顶分组
                parts.append(self._format_21d_params(scheme, compact=True))

                # 如果有更新版本，显示当前版本的参数
                if current_ver > 1 and active_id:
                    try:
                        latest_params = self.get_versioned_params_from_csv(
                            active_id, i, current_ver
                        )
                        if latest_params and len(latest_params) == 21:
                            parts.append(f"\n**方案{i}的当前参数（v{current_ver}，优化后）：**")
                            # 用参数名格式化最新版本
                            param_short_names = [
                                "进口角",
                                "出口角",
                                "弦长",
                                "厚度",
                                "厚度位置",
                                "掠",
                                "弯",
                                "进口角",
                                "出口角",
                                "弦长",
                                "厚度",
                                "厚度位置",
                                "掠",
                                "弯",
                                "进口角",
                                "出口角",
                                "弦长",
                                "厚度",
                                "厚度位置",
                                "掠",
                                "弯",
                            ]
                            for section, start_idx in [("叶根", 0), ("叶中", 7), ("叶顶", 14)]:
                                section_vals = []
                                for j in range(7):
                                    name = param_short_names[start_idx + j]
                                    val = latest_params[start_idx + j]
                                    section_vals.append(f"{name}={_safe_fmt(val)}")
                                parts.append(f"- {section}: {', '.join(section_vals)}")
                    except Exception as e:
                        print(f"[Memory] 读取方案{i}当前版本参数失败: {e}")

        # 评估结果（ML模型预测，非真实仿真）
        eval_results = self.current_state.get("evaluation_results")
        if eval_results:
            parts.append(f"\n### 性能评估结果（基于ML模型的快速预测，非CFD仿真真实值）")
            for idx, result in eval_results.items():
                perf = result.get("performance", {})

                parts.append(
                    f"- 方案{idx}: 流量={_safe_fmt(perf.get('flow_rate'))}, "
                    f"效率={_safe_fmt(perf.get('efficiency'))}, "
                    f"压比={_safe_fmt(perf.get('pressure_ratio'))}"
                )

                # 如果有目标，计算偏差
                targets = self.current_state.get("performance_targets")
                if targets:
                    try:
                        flow_diff = (
                            (
                                (
                                    float(perf.get("flow_rate", 0))
                                    - float(targets.get("flow_rate", 0))
                                )
                                / float(targets.get("flow_rate", 1))
                                * 100
                            )
                            if targets.get("flow_rate")
                            else 0
                        )
                        eff_diff = (
                            (
                                (
                                    float(perf.get("efficiency", 0))
                                    - float(targets.get("efficiency", 0))
                                )
                                / float(targets.get("efficiency", 1))
                                * 100
                            )
                            if targets.get("efficiency")
                            else 0
                        )
                        pr_diff = (
                            (
                                (
                                    float(perf.get("pressure_ratio", 0))
                                    - float(targets.get("pressure_ratio", 0))
                                )
                                / float(targets.get("pressure_ratio", 1))
                                * 100
                            )
                            if targets.get("pressure_ratio")
                            else 0
                        )
                        parts.append(
                            f"  与目标偏差: 流量{flow_diff:+.1f}%, 效率{eff_diff:+.1f}%, 压比{pr_diff:+.1f}%"
                        )
                    except (ValueError, TypeError):
                        pass  # 跳过无法计算的偏差

        # 优化结果
        opt_result = self.current_state.get("optimization_result")
        if opt_result:
            parts.append(f"\n### 最近优化结果")
            result = opt_result.get("result", {})
            config = opt_result.get("config", {})
            improvement = result.get("improvement", {})

            parts.append(f"- 优化方案: 方案{opt_result.get('scheme_index', 'N/A')}")
            parts.append(f"- 优化目标: {config.get('primary_objective', 'N/A')}")
            parts.append(f"- 迭代轮数: {config.get('iterations', 'N/A')}")

            for metric, imp in improvement.items():
                if isinstance(imp, dict):
                    parts.append(
                        f"- {metric}: {_safe_fmt(imp.get('before'))} → {_safe_fmt(imp.get('after'))} "
                        f"({_safe_fmt(imp.get('percent', 0), '+.2f')}%)"
                    )

        # 仿真配置（新增）
        sim_config = self.current_state.get("simulation_config", {})
        if sim_config:
            parts.append(f"\n### 仿真配置参数")
            cfd_cfg = sim_config.get("cfd", {})
            if cfd_cfg:
                parts.append(f"**CFD仿真配置：**")
                parts.append(f"- 出口压力: {cfd_cfg.get('outlet_pressure', 6000)} Pa")

            struct_cfg = sim_config.get("structural", {})
            if struct_cfg:
                parts.append(f"**结构强度配置：**")
                parts.append(f"- 转速: {struct_cfg.get('rotation_speed', 22080)} rpm")
                parts.append(f"- 材料密度: {struct_cfg.get('density', 7850)} kg/m³")
                parts.append(f"- 杨氏模量: {struct_cfg.get('youngs_modulus', 2.1e11):.2e} Pa")
                parts.append(f"- 泊松比: {struct_cfg.get('poisson_ratio', 0.3)}")

            char_cfg = sim_config.get("characteristic", {})
            if char_cfg:
                parts.append(f"**特性线计算配置：**")
                parts.append(f"- 计算模式: {char_cfg.get('mode', 'line')}")
                parts.append(f"- 转速百分比: {char_cfg.get('speed_fractions', [1.0])}")
                parts.append(
                    f"- 初始背压: "
                    f"{char_cfg.get('initial_back_pressure') if char_cfg.get('initial_back_pressure') is not None else '自动继承CFD工况'}"
                )
                parts.append(f"- 压力步长: {char_cfg.get('pressure_step', 1000)} Pa")
                parts.append(
                    f"- 背压范围: {char_cfg.get('min_choke_pressure', -10000)}"
                    f" ～ {char_cfg.get('max_stall_pressure', 20000)} Pa"
                )
                parts.append(f"- 最大迭代次数: {char_cfg.get('max_iterations', 50)}")
                parts.append(f"- 二分精度: {char_cfg.get('binary_search_tolerance', 100)} Pa")
                parts.append(f"- 设计转速: {char_cfg.get('design_speed_rpm', 22080)} rpm")

        # 仿真结果（新增）
        sim_results = self.current_state.get("simulation_results", {})
        if sim_results:
            parts.append(f"\n### CFD/结构仿真结果（基于实际求解器计算的真实性能数据）")
            # 按方案分组显示
            grouped = {}
            for key, result in sim_results.items():
                # key格式: task_id::scheme_idx::version::analysis_type
                parts_key = key.split("::")
                if len(parts_key) >= 4:
                    result_task_id = parts_key[0]
                    scheme_idx = parts_key[1]
                    version = parts_key[2]
                    analysis_type = parts_key[3]

                    if scheme_idx not in grouped:
                        grouped[scheme_idx] = {}
                    grouped[scheme_idx][f"{version}_{analysis_type}"] = result

            for scheme_idx, results in grouped.items():
                parts.append(f"\n**方案{scheme_idx}：**")
                for key, result in results.items():
                    status = result.get("status", "")
                    steps = result.get("completed_steps", [])
                    analysis_type = key.split("_")[-1]
                    version = key.split("_")[0]

                    analysis_name = "CFD仿真" if analysis_type == "cfd" else "结构强度"
                    parts.append(
                        f"- {analysis_name}({version}): {status}, 步骤: {' → '.join(steps)}"
                    )

                    perf = result.get("performance", {})
                    if perf:
                        if analysis_type == "cfd":
                            flow_rate = perf.get(
                                "flow_rate",
                                perf.get("mass_flow_rate", perf.get("MassFlow")),
                            )
                            pressure_ratio = perf.get(
                                "pressure_ratio",
                                perf.get("PressureRatio"),
                            )
                            parts.append(
                                f"  CFD真实流量={_safe_fmt(flow_rate)}, "
                                f"CFD真实效率={_safe_fmt(perf.get('efficiency'))}, "
                                f"CFD真实压比={_safe_fmt(pressure_ratio)}"
                            )

                    # 查找并展示关联的详细CFD性能数据
                    cfd_perf_key = (
                        f"cfd_performance::{result_task_id}::" f"scheme{scheme_idx}_{version}"
                    )
                    cfd_perf_data = self.current_state.get(cfd_perf_key)
                    if cfd_perf_data:
                        if isinstance(cfd_perf_data, str):
                            # performance.txt 的原始文本内容
                            parts.append(f"  [CFD求解器真实性能指标]:\n{cfd_perf_data[:4000]}")
                        elif isinstance(cfd_perf_data, dict):
                            for pk, pv in cfd_perf_data.items():
                                parts.append(f"  {pk}: {_safe_fmt(pv, '.4f')}")

                    # 查找结构强度数据
                    struct_key = (
                        f"structural_stress::{result_task_id}::" f"scheme{scheme_idx}_{version}"
                    )
                    struct_data = self.current_state.get(struct_key)
                    if struct_data:
                        if isinstance(struct_data, str):
                            parts.append(f"  [结构强度分析结果]:\n{struct_data[:4000]}")
                        elif isinstance(struct_data, dict):
                            for sk, sv in struct_data.items():
                                parts.append(f"  {sk}: {sv}")

        # 即使 simulation_results 为空，也检查是否有独立存储的 CFD 性能数据
        if not sim_results:
            cfd_perf_found = False
            for key, value in self.current_state.items():
                if key.startswith(("cfd_performance::", "structural_stress::")) or key.startswith(
                    ("cfd_performance_scheme", "structural_stress_scheme")
                ):
                    if not cfd_perf_found:
                        parts.append(f"\n### CFD/结构仿真性能数据（基于实际求解器计算的真实值）")
                        cfd_perf_found = True
                    parts.append(f"\n**{key}:**")
                    if isinstance(value, str):
                        parts.append(value[:4000])
                    elif isinstance(value, dict):
                        for pk, pv in value.items():
                            parts.append(f"  {pk}: {pv}")

        # 特性线计算结果
        char_results = self.current_state.get("characteristic_results", {})
        if char_results:
            parts.append(f"\n### 特性线计算结果（完整工况性能映射）")
            for char_key, char_data in sorted(char_results.items())[-3:]:
                status = char_data.get("status", "")
                surge_margin = char_data.get("surge_margin")
                speed_results = char_data.get("speed_results", {})
                scheme_index = char_data.get("scheme_index")
                version = char_data.get("version")
                task_id = char_data.get("task_id")
                if scheme_index is not None and version is not None:
                    label = f"方案{scheme_index} V{version}"
                    if task_id:
                        label = f"{task_id} / {label}"
                else:
                    label = char_key.replace("scheme", "方案").replace("_v", " V")

                parts.append(f"\n**{label}：** 状态={status}")
                if surge_margin is not None:
                    parts.append(f"  喘振裕度: {_safe_fmt(surge_margin, '.2f')}%")
                if speed_results:
                    parts.append(f"  计算转速: {', '.join(speed_results.keys())}")
                    for spd, sdata in speed_results.items():
                        num_pts = sdata.get("num_points", 0)
                        # ★ 显示性能范围
                        mf_range = sdata.get("mass_flow_range")
                        pr_range = sdata.get("pressure_ratio_range")
                        ef_range = sdata.get("efficiency_range")
                        range_info = ""
                        if mf_range:
                            range_info += (
                                f" 流量=[{_safe_fmt(mf_range[0])},{_safe_fmt(mf_range[1])}]kg/s"
                            )
                        if pr_range:
                            range_info += (
                                f" 压比=[{_safe_fmt(pr_range[0])},{_safe_fmt(pr_range[1])}]"
                            )
                        if ef_range:
                            range_info += (
                                f" 效率=[{_safe_fmt(ef_range[0])},{_safe_fmt(ef_range[1])}]"
                            )
                        parts.append(f"  - 转速{spd}: {num_pts}个工况点{range_info}")

                        # ★ 向LLM提供完整工况点数据表
                        op_points = sdata.get("operating_points", [])
                        if op_points:
                            parts.append(
                                f"    工况点详细数据 (BackPressure[Pa] | MassFlow[kg/s] | PressureRatio | Efficiency):"
                            )
                            display_points = op_points
                            if len(op_points) > 20:
                                display_points = op_points[:10] + op_points[-10:]
                                parts.append("    （工况点过多，仅显示首尾各10点）")
                            for pt in display_points:
                                if isinstance(pt, dict):
                                    bp = _safe_fmt(pt.get("BackPressure", "N/A"))
                                    mf = _safe_fmt(pt.get("MassFlow", "N/A"), ".4f")
                                    pr = _safe_fmt(pt.get("PressureRatio", "N/A"), ".4f")
                                    ef = _safe_fmt(pt.get("Efficiency", "N/A"), ".4f")
                                    parts.append(f"    | {bp} | {mf} | {pr} | {ef} |")

                if char_data.get("multi_speed_plot"):
                    parts.append(f"  多转速特性线图: {char_data['multi_speed_plot']}")

        return "\n".join(parts) if len(parts) > 1 else ""

    def _generate_task_history(self, max_records: int = 20) -> str:
        """生成最近任务执行历史。"""
        if not self.task_executions:
            return ""

        parts = ["## 任务执行历史"]

        task_names = {
            "design": "叶片设计",
            "evaluate": "性能评估",
            "optimize": "设计优化",
            "visualize": "3D可视化",
            "simulate": "仿真分析",
            "characteristic": "特性线计算",
        }

        recent_tasks = self.task_executions[-max_records:]
        first_number = len(self.task_executions) - len(recent_tasks) + 1
        for i, task in enumerate(recent_tasks, first_number):
            task_type = task.get("task_type", "unknown")
            task_name = task_names.get(task_type, task_type)
            timestamp = task.get("timestamp", "")

            parts.append(f"\n### {i}. {task_name}")

            # 根据任务类型生成详细信息
            if task_type == "design":
                req = task.get("request", {})
                targets = req.get("performance_targets", {})
                result = task.get("result", {})
                parts.append(
                    f"- 目标: 流量={targets.get('flow_rate')}, "
                    f"效率={targets.get('efficiency')}, 压比={targets.get('pressure_ratio')}"
                )
                parts.append(
                    f"- 参数: top_k={req.get('top_k')}, "
                    f"batch_size={req.get('batch_size')}, timesteps={req.get('timesteps')}"
                )
                parts.append(f"- 结果: 生成了 {result.get('num_schemes')} 个方案")
                if result.get("task_id"):
                    parts.append(f"- 任务ID: {result.get('task_id')}")

            elif task_type == "evaluate":
                req = task.get("request", {})
                result = task.get("result", {})
                parts.append(f"- 评估方案: {req.get('scheme_indices')}")
                evaluations = result.get("evaluations", {})
                for idx, eval_result in evaluations.items():
                    perf = eval_result.get("performance", {})
                    parts.append(
                        f"- 方案{idx}结果: 流量={_safe_fmt(perf.get('flow_rate'))}, "
                        f"效率={_safe_fmt(perf.get('efficiency'))}, "
                        f"压比={_safe_fmt(perf.get('pressure_ratio'))}"
                    )

            elif task_type == "optimize":
                req = task.get("request", {})
                config = req.get("config", {})
                result = task.get("result", {})
                improvement = result.get("improvement", {})
                parts.append(f"- 优化方案: 方案{req.get('scheme_index')}")
                parts.append(
                    f"- 优化目标: {config.get('primary_objective')}, "
                    f"迭代{config.get('iterations')}轮"
                )
                for metric, imp in improvement.items():
                    if isinstance(imp, dict):
                        parts.append(f"- {metric}变化: {_safe_fmt(imp.get('percent', 0), '+.2f')}%")

            elif task_type == "visualize":
                req = task.get("request", {})
                result = task.get("result", {})
                parts.append(f"- 可视化方案: {req.get('scheme_indices')}")
                parts.append(f"- 生成图像数: {result.get('num_images')}")

            elif task_type == "simulate":
                req = task.get("request", {})
                result = task.get("result", {})
                analysis_type = req.get("analysis_type", "")
                analysis_name = "CFD仿真" if analysis_type == "cfd" else "结构强度分析"
                parts.append(f"- 分析类型: {analysis_name}")
                parts.append(f"- 目标方案: 方案{req.get('scheme_index')} v{req.get('version', 1)}")
                parts.append(f"- 执行状态: {result.get('status')}")
                parts.append(f"- 完成步骤: {', '.join(result.get('completed_steps', []))}")

                perf = result.get("performance", {})
                if perf:
                    parts.append(
                        f"- 性能结果: 流量={_safe_fmt(perf.get('mass_flow_rate'))}, "
                        f"效率={_safe_fmt(perf.get('efficiency'))}"
                    )

            elif task_type == "characteristic":
                req = task.get("request", {})
                result = task.get("result", {})
                parts.append(f"- 目标方案: 方案{req.get('scheme_index')} v{req.get('version', 1)}")
                parts.append(f"- 执行状态: {result.get('status')}")
                parts.append(f"- 计算转速数: {result.get('num_speeds', 0)}")
                surge_margin = result.get("surge_margin")
                if surge_margin is not None:
                    parts.append(f"- 喘振裕度: {_safe_fmt(surge_margin, '.2f')}%")
                if result.get("multi_speed_plot"):
                    parts.append(f"- 特性线图: {result.get('multi_speed_plot')}")

        return "\n".join(parts)

    def _generate_conversation_history(self, max_turns: int) -> str:
        """生成对话历史摘要"""
        if not self.conversation_history:
            return ""

        # 过滤出用户和助手的对话（不包含系统事件）
        dialogues = [
            msg for msg in self.conversation_history if msg.get("role") in ["user", "assistant"]
        ]

        # 取最近的 N 轮
        recent_dialogues = (
            dialogues[-max_turns * 2 :] if len(dialogues) > max_turns * 2 else dialogues
        )

        if not recent_dialogues:
            return ""

        parts = ["## 最近对话历史"]

        for msg in recent_dialogues:
            role = "用户" if msg.get("role") == "user" else "助手"
            content = msg.get("content", "")
            # 截断过长的内容
            if len(content) > 500:
                content = content[:500] + "..."
            parts.append(f"\n**{role}**: {content}")

        return "\n".join(parts)

    # ==================== 辅助方法 ====================

    def _summarize_schemes(self, schemes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """生成方案摘要（只保留关键参数）"""
        summaries = []
        for scheme in schemes:
            summary = {
                "performance": scheme.get("performance", {}),
                "key_geometry": self._extract_key_params(scheme),
            }
            summaries.append(summary)
        return summaries

    def _extract_key_params(self, scheme: Dict[str, Any]) -> str:
        """提取关键几何参数"""
        # 提取几个最重要的参数
        key_params = []
        param_names = ["Chord_b", "Gamma_b", "Theta_c_b", "Chord_t", "Gamma_t"]

        for name in param_names:
            if name in scheme:
                key_params.append(f"{name}={_safe_fmt(scheme[name])}")

        return ", ".join(key_params) if key_params else "参数详情已保存"

    def _format_21d_params(self, scheme: Dict[str, Any], compact: bool = False) -> str:
        """格式化21维叶片参数"""
        # 21维参数的标准顺序和中文名称
        param_mapping = {
            # 叶根参数（7个）- β₁/β₂/C/T/TP/RS/RB
            "root_Angle_in（叶根进口金属角[°]）": ("叶根β₁(前缘角)", "°"),
            "root_Angle_out（叶根出口金属角[°]）": ("叶根β₂(尾缘角)", "°"),
            "root_Chord（叶根弦长[m]）": ("叶根C(弦长)", "m"),
            "root_THmax_CH（叶根最大相对厚度[%]）": ("叶根T(厚度)", "%"),
            "root_THmaxP（叶根最大相对厚度位置[-]）": ("叶根TP(厚度位置)", ""),
            "root_SWA（叶根掠[m]）": ("叶根RS(掠)", "m"),
            "root_BOWA（叶根弯[m]）": ("叶根RB(弯)", "m"),
            # 叶中参数（7个）- β₁/β₂/C/T/TP/RS/RB
            "mid_Angle_in（叶中进口金属角[°]）": ("叶中β₁(前缘角)", "°"),
            "mid_Angle_out（叶中出口金属角[°]）": ("叶中β₂(尾缘角)", "°"),
            "mid_Chord（叶中弦长[m]）": ("叶中C(弦长)", "m"),
            "mid_THmax_CH（叶中最大相对厚度[%]）": ("叶中T(厚度)", "%"),
            "mid_THmaxP（叶中最大相对厚度位置[-]）": ("叶中TP(厚度位置)", ""),
            "mid_SWA（叶中掠[m]）": ("叶中RS(掠)", "m"),
            "mid_BOWA（叶中弯[m]）": ("叶中RB(弯)", "m"),
            # 叶顶参数（7个）- β₁/β₂/C/T/TP/RS/RB
            "tip_Angle_in（叶顶进口金属角[°]）": ("叶顶β₁(前缘角)", "°"),
            "tip_Angle_out（叶顶出口金属角[°]）": ("叶顶β₂(尾缘角)", "°"),
            "tip_Chord（叶顶弦长[m]）": ("叶顶C(弦长)", "m"),
            "tip_THmax_CH（叶顶最大相对厚度[%]）": ("叶顶T(厚度)", "%"),
            "tip_THmaxP（叶顶最大相对厚度位置[-]）": ("叶顶TP(厚度位置)", ""),
            "tip_SWA（叶顶掠[m]）": ("叶顶RS(掠)", "m"),
            "tip_BOWA（叶顶弯[m]）": ("叶顶RB(弯)", "m"),
        }

        if compact:
            # 紧凑格式：分叶根/叶中/叶顶三行
            parts = []
            for section, prefix in [("叶根", "root_"), ("叶中", "mid_"), ("叶顶", "tip_")]:
                section_params = []
                for full_key, (short_name, unit) in param_mapping.items():
                    if prefix in full_key:
                        value = scheme.get(full_key)
                        if value is not None:
                            section_params.append(
                                f"{short_name.replace(section, '')}={_safe_fmt(value)}"
                            )
                parts.append(f"- {section}: {', '.join(section_params)}")
            return "\n".join(parts)
        else:
            # 详细格式
            parts = []
            for full_key, (short_name, unit) in param_mapping.items():
                value = scheme.get(full_key)
                if value is not None:
                    parts.append(f"- {short_name}: {_safe_fmt(value, '.4f')}{unit}")
            return "\n".join(parts)

    def _format_param_diff_from_csv(
        self, params_v1: List[float], params_latest: List[float]
    ) -> str:
        """
        比较两个版本的21维参数列表，返回差异摘要

        Args:
            params_v1: v1版本的21维参数列表
            params_latest: 最新版本的21维参数列表

        Returns:
            格式化的参数差异字符串
        """
        # 21维参数的标准顺序和简称
        param_names = [
            ("叶根β₁", "°"),
            ("叶根β₂", "°"),
            ("叶根C", "m"),
            ("叶根T", "%"),
            ("叶根TP", ""),
            ("叶根RS", "m"),
            ("叶根RB", "m"),
            ("叶中β₁", "°"),
            ("叶中β₂", "°"),
            ("叶中C", "m"),
            ("叶中T", "%"),
            ("叶中TP", ""),
            ("叶中RS", "m"),
            ("叶中RB", "m"),
            ("叶顶β₁", "°"),
            ("叶顶β₂", "°"),
            ("叶顶C", "m"),
            ("叶顶T", "%"),
            ("叶顶TP", ""),
            ("叶顶RS", "m"),
            ("叶顶RB", "m"),
        ]

        if len(params_v1) != 21 or len(params_latest) != 21:
            return "（参数维度不匹配，无法比较）"

        changed = []
        for i in range(21):
            v1_val = params_v1[i]
            latest_val = params_latest[i]
            if abs(v1_val - latest_val) > 1e-6:  # 有变化
                name, unit = param_names[i]
                # 计算变化百分比（避免除零）
                if abs(v1_val) > 1e-10:
                    pct = (latest_val - v1_val) / abs(v1_val) * 100
                    changed.append(
                        f"  - {name}: {_safe_fmt(v1_val, '.4f')} → {_safe_fmt(latest_val, '.4f')}{unit} ({_safe_fmt(pct, '+.2f')}%)"
                    )
                else:
                    changed.append(
                        f"  - {name}: {_safe_fmt(v1_val, '.4f')} → {_safe_fmt(latest_val, '.4f')}{unit}"
                    )

        if not changed:
            return "（所有参数无变化）"

        return f"共 {len(changed)} 个参数发生变化:\n" + "\n".join(changed)

    def get_scheme_params(self, scheme_index: int) -> Optional[Dict[str, Any]]:
        """获取指定方案的完整21维参数

        Args:
            scheme_index: 方案编号（1-indexed）

        Returns:
            方案的21维参数字典，如果不存在返回None
        """
        schemes = self.current_state.get("design_schemes", [])
        if schemes and 0 < scheme_index <= len(schemes):
            return schemes[scheme_index - 1]
        return None

    @synchronized
    def update_scheme_params(
        self, scheme_index: int, param_updates: Dict[str, float]
    ) -> Dict[str, Any]:
        """更新指定方案的参数

        Args:
            scheme_index: 方案编号（1-indexed）
            param_updates: 要更新的参数字典 {参数名: 新值}

        Returns:
            更新结果：{"success": bool, "message": str, "updated_params": list}
        """
        schemes = self.current_state.get("design_schemes", [])

        if not schemes:
            return {"success": False, "message": "当前没有设计方案", "updated_params": []}

        if not (0 < scheme_index <= len(schemes)):
            return {
                "success": False,
                "message": f"方案{scheme_index}不存在，当前共有{len(schemes)}个方案",
                "updated_params": [],
            }

        # 获取方案
        scheme = schemes[scheme_index - 1]
        updated_params = []
        invalid_params = []

        # 参数名称映射（支持多种输入格式）
        param_aliases = self._get_param_aliases()

        for param_name, new_value in param_updates.items():
            # 尝试匹配参数名
            matched_key = self._match_param_name(param_name, scheme, param_aliases)

            if matched_key:
                old_value = scheme.get(matched_key)
                scheme[matched_key] = new_value
                updated_params.append(
                    {"param": matched_key, "old_value": old_value, "new_value": new_value}
                )
            else:
                invalid_params.append(param_name)

        if updated_params:
            # 更新成功
            schemes[scheme_index - 1] = scheme
            self.current_state["design_schemes"] = schemes

            result_msg = f"方案{scheme_index}参数更新成功：\n"
            for update in updated_params:
                result_msg += f"- {update['param']}: {_safe_fmt(update['old_value'], '.4f')} → {_safe_fmt(update['new_value'], '.4f')}\n"

            if invalid_params:
                result_msg += f"\n⚠️ 以下参数无法识别：{', '.join(invalid_params)}"

            return {"success": True, "message": result_msg, "updated_params": updated_params}
        else:
            return {
                "success": False,
                "message": f"未能识别任何有效参数：{', '.join(invalid_params)}",
                "updated_params": [],
            }

    def _get_param_aliases(self) -> Dict[str, List[str]]:
        """获取参数名称的别名映射"""
        return {
            "root_Angle_in（叶根进口金属角[°]）": [
                "叶根进口角",
                "叶根进口金属角",
                "叶根前缘角",
                "叶根β₁",
                "root_angle_in",
                "进口角叶根",
                "root_β1",
            ],
            "root_Angle_out（叶根出口金属角[°]）": [
                "叶根出口角",
                "叶根出口金属角",
                "叶根尾缘角",
                "叶根β₂",
                "root_angle_out",
                "出口角叶根",
                "root_β2",
            ],
            "root_Chord（叶根弦长[m]）": ["叶根弦长", "叶根C", "root_chord", "弦长叶根"],
            "root_THmax_CH（叶根最大相对厚度[%]）": [
                "叶根厚度",
                "叶根最大厚度",
                "叶根T",
                "root_thmax",
            ],
            "root_THmaxP（叶根最大相对厚度位置[-]）": ["叶根厚度位置", "叶根TP", "root_thmaxp"],
            "root_SWA（叶根掠[m]）": ["叶根swa", "叶根掠", "叶根RS", "root_swa", "root_rs"],
            "root_BOWA（叶根弯[m]）": ["叶根弯", "叶根RB", "root_bowa", "root_rb"],
            "mid_Angle_in（叶中进口金属角[°]）": [
                "叶中进口角",
                "叶中进口金属角",
                "叶中前缘角",
                "叶中β₁",
                "mid_angle_in",
                "进口角叶中",
                "mid_β1",
            ],
            "mid_Angle_out（叶中出口金属角[°]）": [
                "叶中出口角",
                "叶中出口金属角",
                "叶中尾缘角",
                "叶中β₂",
                "mid_angle_out",
                "出口角叶中",
                "mid_β2",
            ],
            "mid_Chord（叶中弦长[m]）": ["叶中弦长", "叶中C", "mid_chord", "弦长叶中"],
            "mid_THmax_CH（叶中最大相对厚度[%]）": [
                "叶中厚度",
                "叶中最大厚度",
                "叶中T",
                "mid_thmax",
            ],
            "mid_THmaxP（叶中最大相对厚度位置[-]）": ["叶中厚度位置", "叶中TP", "mid_thmaxp"],
            "mid_SWA（叶中掠[m]）": ["叶中swa", "叶中掠", "叶中RS", "mid_swa", "mid_rs"],
            "mid_BOWA（叶中弯[m]）": ["叶中弯", "叶中RB", "mid_bowa", "mid_rb"],
            "tip_Angle_in（叶顶进口金属角[°]）": [
                "叶顶进口角",
                "叶顶进口金属角",
                "叶顶前缘角",
                "叶顶β₁",
                "tip_angle_in",
                "进口角叶顶",
                "tip_β1",
            ],
            "tip_Angle_out（叶顶出口金属角[°]）": [
                "叶顶出口角",
                "叶顶出口金属角",
                "叶顶尾缘角",
                "叶顶β₂",
                "tip_angle_out",
                "出口角叶顶",
                "tip_β2",
            ],
            "tip_Chord（叶顶弦长[m]）": ["叶顶弦长", "叶顶C", "tip_chord", "弦长叶顶"],
            "tip_THmax_CH（叶顶最大相对厚度[%]）": [
                "叶顶厚度",
                "叶顶最大厚度",
                "叶顶T",
                "tip_thmax",
            ],
            "tip_THmaxP（叶顶最大相对厚度位置[-]）": ["叶顶厚度位置", "叶顶TP", "tip_thmaxp"],
            "tip_SWA（叶顶掠[m]）": ["叶顶swa", "叶顶掠", "叶顶RS", "tip_swa", "tip_rs"],
            "tip_BOWA（叶顶弯[m]）": ["叶顶弯", "叶顶RB", "tip_bowa", "tip_rb"],
        }

    def _match_param_name(
        self, input_name: str, scheme: Dict, aliases: Dict[str, List[str]]
    ) -> Optional[str]:
        """匹配参数名称"""
        input_lower = input_name.lower().replace(" ", "").replace("_", "")

        # 直接匹配
        if input_name in scheme:
            return input_name

        # 别名匹配
        for full_key, alias_list in aliases.items():
            if full_key in scheme:
                for alias in alias_list:
                    if alias.lower().replace(" ", "").replace("_", "") == input_lower:
                        return full_key
                # 检查部分匹配
                if input_lower in full_key.lower().replace(" ", "").replace("_", ""):
                    return full_key

        return None

    def get_task_count(self) -> Dict[str, int]:
        """获取各类任务的执行次数"""
        counts = {
            "design": 0,
            "evaluate": 0,
            "optimize": 0,
            "visualize": 0,
            "simulate": 0,
            "characteristic": 0,
        }
        for task in self.task_executions:
            task_type = task.get("task_type", "")
            if task_type in counts:
                counts[task_type] += 1
        return counts

    @synchronized
    def clear(self):
        """清空记忆（开始新会话时调用）"""
        self.conversation_history = []
        self.task_executions = []
        self.current_state = {
            "performance_targets": None,
            "design_params": None,
            "design_schemes": None,
            "evaluation_results": None,
            "optimization_result": None,
            "selected_optimization_output": None,
            "visualization_info": None,
            "design_tasks": {},
            "active_task_id": None,
            "scheme_versions": {},
            "simulation_config": {
                "cfd": {"outlet_pressure": 6000.0},
                "structural": {
                    "rotation_speed": 22080,
                    "density": 7850,
                    "youngs_modulus": 2.1e11,
                    "poisson_ratio": 0.3,
                },
                "characteristic": deepcopy(CHARACTERISTIC_CONFIG_DEFAULTS),
            },
            "simulation_results": {},
            "pending_recalculation": {},
            "characteristic_results": {},
            "performance_comparison": {},
            "token_usage": {
                "total": {"input": 0, "output": 0, "total": 0},
                "by_agent": {},
                "by_task": {},
                "call_log": [],
            },
        }
        self.visualization_history = []
        self.session_start_time = datetime.now()

    def _snapshot_unlocked(self) -> Dict[str, Any]:
        return deepcopy(
            {
                "_schema_version": MEMORY_SCHEMA_VERSION,
                "conversation_history": self.conversation_history,
                "task_executions": self.task_executions,
                "current_state": self.current_state,
                "visualization_history": self.visualization_history,
                "session_start_time": self.session_start_time.isoformat(),
            }
        )

    def snapshot(self) -> Dict[str, Any]:
        """Return a detached persistence snapshot while holding the model lock."""

        with self._lock:
            return self._snapshot_unlocked()

    def to_dict(self) -> Dict[str, Any]:
        """导出线程安全的深拷贝字典（用于调试或持久化）。"""

        return self.snapshot()

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ConversationMemory":
        """从字典恢复记忆实例（跨会话持久化）"""
        if not isinstance(data, dict):
            raise ValueError("会话 JSON 根节点必须是对象")
        data = deepcopy(_migrate_legacy_param_keys(data))
        if not isinstance(data.get("conversation_history", []), list):
            raise ValueError("conversation_history 必须是数组")
        if not isinstance(data.get("task_executions", []), list):
            raise ValueError("task_executions 必须是数组")
        if not isinstance(data.get("visualization_history", []), list):
            raise ValueError("visualization_history 必须是数组")
        if not isinstance(data.get("current_state", {}), dict):
            raise ValueError("current_state 必须是对象")
        instance = cls()
        instance.conversation_history = data.get("conversation_history", [])
        instance.task_executions = data.get("task_executions", [])
        instance.visualization_history = data.get("visualization_history", [])
        # 旧消息按原始顺序和既有元数据补写确定性 legacy message ID。
        _stamp_legacy_message_ids(instance.conversation_history)

        # 恢复 current_state（与默认值合并，确保新增字段不会丢失）
        saved_state = data.get("current_state", {})
        for key, value in saved_state.items():
            if key == "simulation_config":
                # 深度合并仿真配置，保留默认值中的新增字段
                default_sim = instance.current_state.get("simulation_config", {})
                for sub_key, sub_val in value.items():
                    if sub_key == "characteristic" and isinstance(sub_val, dict):
                        sub_val = deepcopy(sub_val)
                        if "mode" not in sub_val:
                            saved_speeds = sub_val.get("speed_fractions")
                            sub_val["mode"] = (
                                "map"
                                if isinstance(saved_speeds, (list, tuple))
                                and len(saved_speeds) >= 2
                                else "line"
                            )
                        if (
                            "design_speed_rpm" not in sub_val
                            and "design_angular_velocity" in sub_val
                        ):
                            sub_val["design_speed_rpm"] = sub_val["design_angular_velocity"]
                        if "initial_back_pressure" not in sub_val and "initial_pressure" in sub_val:
                            sub_val["initial_back_pressure"] = sub_val["initial_pressure"]
                        sub_val.pop("design_angular_velocity", None)
                        sub_val.pop("initial_pressure", None)
                        sub_val.pop("convergence_target", None)
                    if (
                        sub_key in default_sim
                        and isinstance(default_sim[sub_key], dict)
                        and isinstance(sub_val, dict)
                    ):
                        default_sim[sub_key].update(sub_val)
                    else:
                        default_sim[sub_key] = sub_val
                instance.current_state["simulation_config"] = default_sim
            else:
                instance.current_state[key] = value

        instance._normalize_pending_recalculation()

        # 恢复会话开始时间
        start_time_str = data.get("session_start_time")
        if start_time_str:
            try:
                instance.session_start_time = datetime.fromisoformat(start_time_str)
            except (ValueError, TypeError):
                pass  # 保留默认的 datetime.now()

        return instance

    @synchronized
    def save_to_file(self, filepath: str):
        """Compatibility helper delegating persistence to the JSON store primitive."""

        from .store import atomic_write_json

        data = self.to_dict()
        data["_save_time"] = datetime.now().isoformat()
        atomic_write_json(filepath, data)
        print(f"[Memory] 会话已保存: {filepath}")

    @classmethod
    def load_from_file(cls, filepath: str) -> Optional["ConversationMemory"]:
        """Compatibility helper delegating parsing to the JSON store primitive."""

        from .store import load_json_file

        try:
            data = load_json_file(filepath)
        except Exception as exc:
            print(f"[Memory] load failed: {exc}")
            return None
        if data is None:
            print(f"[Memory] file not found: {filepath}")
            return None
        try:
            instance = cls.from_dict(data)
            print(f"[Memory] session restored: {filepath}")
            print(f"  - conversations: {len(instance.conversation_history)}")
            print(f"  - task_executions: {len(instance.task_executions)}")
            print(f"  - design_tasks: {len(instance.current_state.get('design_tasks', {}))}")
            print(f"  - visualization_history: {len(instance.visualization_history)}")
            return instance
        except Exception as exc:
            print(f"[Memory] load failed: {exc}")
            return None

    def __repr__(self):
        task_counts = self.get_task_count()
        active_task = self.get_active_task_id() or "None"
        return (
            f"ConversationMemory("
            f"conversations={len(self.conversation_history)}, "
            f"tasks={sum(task_counts.values())}, "
            f"active_task={active_task}, "
            f"session_start={self.session_start_time.strftime('%H:%M:%S')})"
        )


__all__ = ["ConversationMemory", "MEMORY_SCHEMA_VERSION"]
