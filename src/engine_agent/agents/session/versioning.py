"""Design, scheme, and simulation version behavior for session models."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import os
import re
from typing import Any, Dict, List, Optional

from engine_agent.platform.paths import validate_run_id

from ._utils import safe_fmt as _safe_fmt
from ._utils import synchronized
from ..state import CHARACTERISTIC_CONFIG_DEFAULTS


def _task_scheme_version_key(
    task_id: str | None,
    scheme_index: int,
    version: int,
) -> str:
    """构造不会在不同设计任务间碰撞的结果键。"""
    scheme_version = f"scheme{scheme_index}_v{version}"
    return f"{task_id}::{scheme_version}" if task_id else scheme_version


def _task_scoped_result(
    results: Dict[str, Any],
    task_id: str | None,
    scheme_index: int,
    version: int,
) -> Dict[str, Any] | None:
    """读取任务作用域结果，并只兼容身份一致的旧版无作用域记录。"""
    scoped = results.get(_task_scheme_version_key(task_id, scheme_index, version))
    if isinstance(scoped, dict):
        return scoped

    legacy = results.get(f"scheme{scheme_index}_v{version}")
    if not isinstance(legacy, dict):
        return None
    legacy_task_id = legacy.get("task_id")
    if task_id and legacy_task_id and legacy_task_id != task_id:
        return None
    return legacy


def _task_scoped_metric(
    state: Dict[str, Any],
    prefix: str,
    task_id: str | None,
    scheme_index: int,
    version: int,
    analysis_type: str,
) -> Any:
    """读取任务作用域工程指标；旧键仅在任务身份唯一时兼容。"""
    scoped_key = (
        f"{prefix}::{task_id}::scheme{scheme_index}_v{version}"
        if task_id
        else f"{prefix}_scheme{scheme_index}_v{version}"
    )
    if scoped_key in state:
        return state[scoped_key]

    if task_id:
        simulation_record = state.get("simulation_results", {}).get(
            f"{task_id}::{scheme_index}::v{version}::{analysis_type}"
        )
        if isinstance(simulation_record, dict) and simulation_record.get("performance"):
            return simulation_record["performance"]

    design_tasks = state.get("design_tasks")
    if not (task_id and isinstance(design_tasks, dict) and set(design_tasks) == {task_id}):
        return None
    return state.get(f"{prefix}_scheme{scheme_index}_v{version}")


class VersioningMixin:
    """Version and engineering-result operations over current_state."""

    @synchronized
    def register_design_task(
        self,
        task_id: str,
        targets: Dict[str, float],
        scheme_count: int,
        csv_path: str | None = None,
        config: Dict[str, Any] = None,
        scheme_csv_paths: Dict[int, str] = None,
        design_ref: Dict[str, Any] | None = None,
        source: str = "design",
    ):
        """
        注册新的设计任务

        Args:
            task_id: 任务ID（如 "task_20260107_103000"）
            targets: 性能目标 {MassOut, IsEff2, PressRatio}
            scheme_count: 生成的方案数量
            csv_path: 原始CSV文件路径（兼容性）
            config: 设计配置（top_k, batch_size, timesteps）
            scheme_csv_paths: 各方案的版本化CSV路径 {1: "path/scheme1_v1.csv", ...}
        """
        # 旧版会话可能用全局布尔值表示“待重算”。在加入新设计前先把它
        # 固化为当时已存在的方案集合，避免新方案的首次仿真被误升为 v2。
        self._normalize_pending_recalculation()
        safe_ref = dict(design_ref or {})
        ref_by_scheme = {
            int(item["scheme_index"]): dict(item)
            for item in safe_ref.get("schemes", [])
            if isinstance(item, dict)
            and type(item.get("scheme_index")) is int
            and item.get("artifact_id")
        }
        task_record = {
            "task_id": task_id,
            "timestamp": datetime.now().isoformat(),
            "targets": targets,
            "scheme_count": scheme_count,
            "config": config or {},
            "design_ref": safe_ref or None,
            "source": source,
        }
        # Lazy compatibility only: new callers persist identity/artifact ids and pass no paths.
        if csv_path:
            task_record["csv_path"] = csv_path
        if scheme_csv_paths:
            task_record["scheme_csv_paths"] = dict(scheme_csv_paths)
        self.current_state["design_tasks"][task_id] = task_record

        # 设为当前活跃任务
        self.current_state["active_task_id"] = task_id
        self.current_state["selected_optimization_output"] = None
        if safe_ref:
            self.current_state["active_design_ref"] = safe_ref
        self.current_state["selected_scheme_indices"] = [1] if scheme_count else []

        # 初始化所有方案的版本记录（v1）
        for idx in range(1, scheme_count + 1):
            scheme_key = f"{task_id}::{idx}"
            # 使用版本化的独立 CSV 路径（如果有）
            individual_csv_path = (
                scheme_csv_paths.get(idx, csv_path) if scheme_csv_paths else csv_path
            )
            reference = ref_by_scheme.get(idx, {})
            version_record = {
                "version": 1,
                "timestamp": datetime.now().isoformat(),
                "source": source,
                "artifact_id": reference.get("artifact_id"),
                "modification": None,
                "algorithm": None,
                "source_version": None,
                "selected": False,
                "feasible": None,
                "constraint_violation": None,
            }
            if individual_csv_path:
                version_record["csv_path"] = individual_csv_path
            self.current_state["scheme_versions"][scheme_key] = {
                "current_version": 1,
                "versions": [version_record],
            }
            print(
                f"[Memory] 初始化方案{idx}版本记录: v1, artifact={reference.get('artifact_id', 'N/A')}"
            )

    @synchronized
    def set_active_design_ref(
        self,
        design_ref: Dict[str, Any],
        selected_scheme_indices: List[int] | None = None,
    ) -> None:
        """Persist a path-free active design selection."""

        self.current_state["active_design_ref"] = dict(design_ref)
        self.current_state["selected_scheme_indices"] = list(selected_scheme_indices or [])
        self.current_state["selected_optimization_output"] = None
        task_id = design_ref.get("design_task_id")
        if task_id:
            self.current_state["active_task_id"] = task_id

    @synchronized
    def record_scheme_version(
        self,
        task_id: str,
        scheme_idx: int,
        version: int,
        artifact_id: str,
        modification_detail: str,
        *,
        source: str = "optimization",
        params: Dict[str, Any] | None = None,
        algorithm: str | None = None,
        source_version: int | None = None,
        selected: bool = False,
        feasible: bool | None = None,
        constraint_violation: float | None = None,
    ) -> int:
        """Record a version already created and verified by the component."""

        if not isinstance(scheme_idx, int) or isinstance(scheme_idx, bool) or scheme_idx < 1:
            raise ValueError("scheme_idx 必须是正整数")
        if not re.fullmatch(r"task_\d{8}_\d{6}(?:_[A-Za-z0-9_-]+)?", task_id or ""):
            raise ValueError(f"非法 task_id: {task_id!r}")
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise ValueError("version 必须是正整数")
        if not isinstance(artifact_id, str) or not re.fullmatch(r"a_[0-9a-f]{16}", artifact_id):
            raise ValueError("artifact_id 非法")
        scheme_key = f"{task_id}::{scheme_idx}"
        scheme_versions = self.current_state["scheme_versions"]
        version_info = scheme_versions.get(scheme_key)
        if version_info is None:
            if version != 1:
                raise ValueError(f"版本必须连续追加：期望v1，实际v{version}")
            version_info = {"current_version": 0, "versions": []}
            scheme_versions[scheme_key] = version_info
        versions = version_info.setdefault("versions", [])
        existing_record = next(
            (
                record
                for record in versions
                if isinstance(record, dict) and record.get("version") == version
            ),
            None,
        )
        if existing_record is not None:
            if existing_record.get("artifact_id") == artifact_id:
                return version
            raise ValueError(
                f"版本v{version}已登记为其他 Artifact: " f"{existing_record.get('artifact_id')!r}"
            )
        expected = int(version_info.get("current_version", 0)) + 1
        if version != expected:
            raise ValueError(f"版本必须连续追加：期望v{expected}，实际v{version}")
        if selected:
            for existing in versions:
                if isinstance(existing, dict):
                    existing["selected"] = False
        versions.append(
            {
                "version": version,
                "timestamp": datetime.now().isoformat(),
                "source": source,
                "artifact_id": artifact_id,
                "modification": modification_detail,
                "params": params,
                "algorithm": algorithm,
                "source_version": source_version,
                "selected": bool(selected),
                "feasible": feasible,
                "constraint_violation": constraint_violation,
            }
        )
        version_info["current_version"] = version
        return version

    @synchronized
    def set_selected_optimization_output(self, output: Dict[str, Any] | None) -> None:
        """Persist the exact optimization version selected for downstream work."""

        self.current_state["selected_optimization_output"] = (
            deepcopy(output) if isinstance(output, dict) else None
        )

    @synchronized
    def set_selected_scheme_version(
        self,
        task_id: str,
        scheme_idx: int,
        version: int,
    ) -> None:
        """Mark exactly one already-recorded version as selected for a scheme."""

        target_info = self.get_scheme_version_info(task_id, scheme_idx)
        if not isinstance(target_info, dict):
            raise ValueError(f"方案版本记录不存在: {task_id}::{scheme_idx}")
        records = [record for record in target_info.get("versions", []) if isinstance(record, dict)]
        if not any(record.get("version") == version for record in records):
            raise ValueError(f"方案版本不存在: {task_id}::{scheme_idx} v{version}")
        prefix = f"{task_id}::"
        for scheme_key, version_info in self.current_state.get("scheme_versions", {}).items():
            if not str(scheme_key).startswith(prefix) or not isinstance(version_info, dict):
                continue
            for record in version_info.get("versions", []):
                if isinstance(record, dict):
                    record["selected"] = (
                        scheme_key == f"{task_id}::{scheme_idx}"
                        and record.get("version") == version
                    )

    def get_active_task_id(self) -> Optional[str]:
        """获取当前活跃的设计任务ID"""
        return self.current_state.get("active_task_id")

    def get_design_task(self, task_id: str = None) -> Optional[Dict[str, Any]]:
        """获取设计任务信息"""
        if task_id is None:
            task_id = self.get_active_task_id()
        if task_id:
            return self.current_state.get("design_tasks", {}).get(task_id)
        return None

    def list_design_tasks(self) -> List[Dict[str, Any]]:
        """列出所有设计任务"""
        tasks = self.current_state.get("design_tasks", {})
        active_id = self.get_active_task_id()

        result = []
        for task_id, task in tasks.items():
            result.append({**task, "is_active": task_id == active_id})

        return sorted(result, key=lambda x: x.get("timestamp", ""), reverse=True)

    @synchronized
    def switch_active_task(self, task_id: str) -> bool:
        """切换当前活跃的设计任务"""
        if task_id in self.current_state.get("design_tasks", {}):
            self.current_state["active_task_id"] = task_id
            self.current_state["selected_optimization_output"] = None
            return True
        return False

    # ==================== 方案版本管理（新增）====================

    def get_scheme_version_info(self, task_id: str, scheme_idx: int) -> Optional[Dict[str, Any]]:
        """获取方案的版本信息"""
        scheme_key = f"{task_id}::{scheme_idx}"
        return self.current_state.get("scheme_versions", {}).get(scheme_key)

    def get_current_scheme_version(self, task_id: str, scheme_idx: int) -> int:
        """获取方案的当前版本号"""
        version_info = self.get_scheme_version_info(task_id, scheme_idx)
        if version_info:
            return version_info.get("current_version", 1)
        return 1

    @synchronized
    def create_scheme_version(
        self,
        task_id: str,
        scheme_idx: int,
        csv_path: str,
        modification_detail: str,
        params: Dict[str, Any] = None,
    ) -> int:
        """
        创建方案的新版本

        Args:
            task_id: 设计任务ID
            scheme_idx: 方案索引（1-indexed）
            csv_path: 新版本的CSV文件路径
            modification_detail: 修改详情描述
            params: 修改后的参数（可选）

        Returns:
            新版本号
        """
        if not isinstance(scheme_idx, int) or scheme_idx < 1:
            raise ValueError("scheme_idx 必须是正整数")
        if not re.fullmatch(r"task_\d{8}_\d{6}(?:_[A-Za-z0-9_-]+)?", task_id or ""):
            raise ValueError(f"非法 task_id: {task_id!r}")

        scheme_key = f"{task_id}::{scheme_idx}"
        existing_info = self.current_state["scheme_versions"].get(scheme_key)
        current_version = existing_info.get("current_version", 1) if existing_info else 1
        new_version = current_version + 1

        csv_realpath = os.path.realpath(csv_path)
        if not os.path.isfile(csv_realpath):
            raise ValueError("版本 CSV 文件不存在")
        known_paths = [
            item.get("csv_path")
            for item in (existing_info or {}).get("versions", [])
            if isinstance(item, dict) and item.get("csv_path")
        ]
        design_task = self.current_state.get("design_tasks", {}).get(task_id, {})
        known_paths.extend(
            path for path in (design_task.get("scheme_csv_paths", {}) or {}).values() if path
        )
        if design_task.get("csv_path"):
            known_paths.append(design_task["csv_path"])
        allowed_directories = {os.path.dirname(os.path.realpath(path)) for path in known_paths}
        if not allowed_directories or os.path.dirname(csv_realpath) not in allowed_directories:
            raise ValueError("版本 CSV 必须与已登记的设计制品位于同一目录")
        expected_name = f"scheme{scheme_idx}_v{new_version}.csv"
        if os.path.basename(csv_realpath) != expected_name:
            raise ValueError(f"版本 CSV 文件名应为 {expected_name}")

        # 所有输入和文件校验成功后才初始化/修改状态，避免失败时留下半成品记录。
        if existing_info is None:
            existing_info = {"current_version": 1, "versions": []}
            self.current_state["scheme_versions"][scheme_key] = existing_info
        version_info = existing_info

        # 添加新版本记录
        version_info["versions"].append(
            {
                "version": new_version,
                "timestamp": datetime.now().isoformat(),
                "source": "user_modification",
                "csv_path": csv_path,
                "modification": modification_detail,
                "params": params,
            }
        )

        version_info["current_version"] = new_version

        return new_version

    def get_scheme_csv_path(
        self, task_id: str, scheme_idx: int, version: int = None
    ) -> Optional[str]:
        """
        获取指定方案版本的CSV路径

        Args:
            task_id: 设计任务ID
            scheme_idx: 方案索引（1-indexed）
            version: 版本号（None表示使用当前版本）

        Returns:
            CSV文件路径
        """
        version_info = self.get_scheme_version_info(task_id, scheme_idx)
        if not version_info:
            return None

        if version is None:
            version = version_info.get("current_version", 1)

        for v in version_info.get("versions", []):
            if v.get("version") == version:
                return v.get("csv_path")

        return None

    def get_all_scheme_versions(self, task_id: str, scheme_idx: int) -> List[Dict[str, Any]]:
        """
        获取方案的所有版本列表

        Args:
            task_id: 设计任务ID
            scheme_idx: 方案索引（1-indexed）

        Returns:
            版本列表，每个元素包含 version, timestamp, modification 等信息
        """
        version_info = self.get_scheme_version_info(task_id, scheme_idx)
        if not version_info:
            return [{"version": 1, "is_initial": True}]

        versions = version_info.get("versions", [])
        # 如果没有版本记录，说明只有初始版本
        if not versions:
            return [{"version": 1, "is_initial": True}]

        return versions

    def get_versioned_params_from_csv(
        self, task_id: str, scheme_idx: int, version: int = None
    ) -> Optional[List[float]]:
        """
        从版本化CSV文件中读取22维参数

        Args:
            task_id: 设计任务ID
            scheme_idx: 方案索引（1-indexed）
            version: 版本号（None表示使用当前版本）

        Returns:
            22维参数列表，失败返回 None
        """
        # 确定版本号
        if version is None:
            version = self.get_current_scheme_version(task_id, scheme_idx)

        # 会话记录是 Agent 层唯一可信的组件制品引用；物理路径由组件在写入时决定。
        csv_path = self.get_scheme_csv_path(task_id, scheme_idx, version)
        try:
            from engine_agent.agents.tool_execution import invoke_component_operation

            return invoke_component_operation(
                "compressor",
                "read_design_version_params",
                task_id,
                scheme_idx,
                version,
                legacy_reference=csv_path,
            )
        except Exception as e:
            print(f"[Memory] 组件拒绝设计版本读取: {e}")
            return None

    def list_all_design_tasks(self) -> List[Dict[str, Any]]:
        """
        获取所有设计任务列表

        Returns:
            设计任务列表，每个元素包含 task_id, timestamp, scheme_count 等信息
        """
        design_tasks = self.current_state.get("design_tasks", {})
        task_list = []

        for task_id, task_info in design_tasks.items():
            task_list.append(
                {
                    "task_id": task_id,
                    "timestamp": task_info.get("timestamp"),
                    "scheme_count": task_info.get("scheme_count", 0),
                    "performance_targets": task_info.get("performance_targets", {}),
                    "is_active": task_id == self.get_active_task_id(),
                }
            )

        # 按时间戳排序（最新的在前）
        task_list.sort(key=lambda x: x.get("timestamp", ""), reverse=True)
        return task_list

    # ==================== 仿真配置管理（新增）====================

    def get_simulation_config(self, analysis_type: str = None) -> Dict[str, Any]:
        """获取与会话内部状态脱离的仿真配置快照。"""
        config = self.current_state.get(
            "simulation_config",
            {
                "cfd": {
                    "outlet_pressure": 1.8010919,
                    "partitions": 20,
                    "max_iterations": 605,
                },
                "structural": {
                    "rotation_speed": 61000,
                    "density": 4500,
                    "youngs_modulus": 1.11e11,
                    "poisson_ratio": 0.3,
                },
                "characteristic": deepcopy(CHARACTERISTIC_CONFIG_DEFAULTS),
            },
        )

        if analysis_type:
            return deepcopy(config.get(analysis_type, {}))
        return deepcopy(config)

    def _normalize_pending_recalculation(self) -> None:
        """将旧版全局重算标志迁移为有界的方案键快照。"""
        pending_map = self.current_state.setdefault("pending_recalculation", {})
        if not isinstance(pending_map, dict):
            self.current_state["pending_recalculation"] = {}
            return

        scheme_versions = self.current_state.get("scheme_versions", {})
        current_keys = (
            {key for key in scheme_versions if isinstance(key, str) and "::" in key}
            if isinstance(scheme_versions, dict)
            else set()
        )

        for analysis_type, pending in list(pending_map.items()):
            keys = set()
            if pending is True:
                keys = set(current_keys)
            elif isinstance(pending, dict):
                if isinstance(pending.get("keys"), list):
                    keys = {
                        key
                        for key in pending["keys"]
                        if isinstance(key, str) and key in current_keys
                    }
                elif pending.get("all"):
                    cleared = {key for key in pending.get("cleared", []) if isinstance(key, str)}
                    keys = current_keys - cleared

            if keys:
                pending_map[analysis_type] = {"keys": sorted(keys)}
            else:
                pending_map.pop(analysis_type, None)

    @synchronized
    def update_simulation_config(
        self, analysis_type: str, param_updates: Dict[str, Any]
    ) -> Dict[str, Any]:
        """
        更新仿真配置参数

        Args:
            analysis_type: "cfd"、"structural" 或 "characteristic"
            param_updates: 参数更新 {param_name: new_value}

        Returns:
            更新结果
        """
        if "simulation_config" not in self.current_state:
            self.current_state["simulation_config"] = {
                "cfd": {
                    "outlet_pressure": 1.8010919,
                    "partitions": 20,
                    "max_iterations": 605,
                },
                "structural": {
                    "rotation_speed": 61000,
                    "density": 4500,
                    "youngs_modulus": 1.11e11,
                    "poisson_ratio": 0.3,
                },
                "characteristic": deepcopy(CHARACTERISTIC_CONFIG_DEFAULTS),
            }

        config = deepcopy(self.current_state["simulation_config"].get(analysis_type, {}))
        updated = []

        for param, value in param_updates.items():
            if param in config:
                old_val = deepcopy(config[param])
                if value != old_val:
                    config[param] = deepcopy(value)
                    updated.append(
                        {
                            "param": param,
                            "old": old_val,
                            "new": deepcopy(value),
                        }
                    )

        self.current_state["simulation_config"][analysis_type] = config

        # 标记需要重新计算（参数变更后需要重新执行仿真）
        if updated:
            self._normalize_pending_recalculation()
            affected_keys = sorted(self.current_state.get("scheme_versions", {}).keys())
            pending_map = self.current_state.setdefault("pending_recalculation", {})
            if affected_keys:
                pending_map[analysis_type] = {"keys": affected_keys}
                print(
                    f"[Memory] 参数已变更，标记 {analysis_type} 的 "
                    f"{len(affected_keys)} 个现有方案需要重新计算"
                )
            else:
                pending_map.pop(analysis_type, None)

        return {"success": bool(updated), "updated_params": updated}

    @synchronized
    def needs_recalculation(
        self,
        analysis_type: str,
        task_id: str = None,
        scheme_index: int = None,
    ) -> bool:
        """检查是否需要重新计算（因参数变更）"""
        self._normalize_pending_recalculation()
        pending = self.current_state.get("pending_recalculation", {}).get(analysis_type, {})
        keys = pending.get("keys", []) if isinstance(pending, dict) else []
        if not task_id or not isinstance(scheme_index, int):
            return bool(keys)
        return f"{task_id}::{scheme_index}" in keys

    @synchronized
    def clear_recalculation_flag(
        self,
        analysis_type: str,
        task_id: str = None,
        scheme_index: int = None,
    ):
        """仅清除成功方案的重算标志；未运行或失败方案保持 dirty。"""
        self._normalize_pending_recalculation()
        pending_map = self.current_state.get("pending_recalculation", {})
        pending = pending_map.get(analysis_type)
        if task_id and isinstance(scheme_index, int) and isinstance(pending, dict):
            key = f"{task_id}::{scheme_index}"
            keys = [item for item in pending.get("keys", []) if item != key]
            if keys:
                pending["keys"] = keys
            else:
                pending_map.pop(analysis_type, None)
            print(f"[Memory] 已清除 {analysis_type} {key} 的重新计算标志")
        elif analysis_type in pending_map:
            pending_map.pop(analysis_type, None)
            print(f"[Memory] 已清除 {analysis_type} 全局重新计算标志")

    @synchronized
    def create_simulation_version(
        self,
        task_id: str,
        scheme_index: int,
        analysis_type: str,
        config_used: Dict[str, Any],
        reason: str = "",
    ) -> int:
        """
        为仿真参数变更创建新版本

        当仿真参数（如转速、出口压力）变更时，创建新版本而不是覆盖旧结果
        这样可以保留历史记录，便于对比不同参数下的仿真结果

        设计参数的读取和新版本写入都通过工程组件完成，记忆层不接触物理路径。

        Args:
            task_id: 设计任务ID
            scheme_index: 方案索引
            analysis_type: "cfd" 或 "structural"
            config_used: 本次使用的仿真配置
            reason: 创建新版本的原因

        Returns:
            新版本号
        """
        if not task_id:
            task_id = self.get_active_task_id()

        if not task_id:
            print(f"[Memory] 警告: 无法创建仿真版本，task_id 为空")
            return None

        # 获取当前版本
        current_version = self.get_current_scheme_version(task_id, scheme_index)
        if current_version is None:
            current_version = 1

        # 创建新版本
        new_version = current_version + 1

        try:
            from engine_agent.agents.tool_execution import invoke_component_operation

            params_22d = invoke_component_operation(
                "compressor",
                "read_design_version_params",
                task_id,
                scheme_index,
                current_version,
                legacy_reference=self.get_scheme_csv_path(task_id, scheme_index, current_version),
            )
            invoke_component_operation(
                "compressor",
                "write_versioned_scheme_csv",
                task_id,
                scheme_index,
                new_version,
                params_22d,
            )
            reference = invoke_component_operation(
                "compressor",
                "describe_design_version",
                task_id,
                scheme_index,
                new_version,
            )
        except Exception as e:
            print(f"[Memory] 工程组件创建仿真版本失败: {e}")
            return None

        try:
            recorded_version = self.record_scheme_version(
                task_id,
                scheme_index,
                new_version,
                reference["artifact_id"],
                reason or f"{analysis_type} 配置变更",
                source="simulation",
            )
        except (KeyError, TypeError, ValueError) as exc:
            print(f"[Memory] 仿真版本登记失败: {exc}")
            return None

        # 构建版本记录键（与 get_scheme_version_info 一致）
        version_key = f"{task_id}::{scheme_index}"

        # 初始化版本历史（如果不存在）
        if "simulation_version_history" not in self.current_state:
            self.current_state["simulation_version_history"] = {}

        if version_key not in self.current_state["simulation_version_history"]:
            self.current_state["simulation_version_history"][version_key] = []

        # 记录新版本信息
        version_record = {
            "version": new_version,
            "analysis_type": analysis_type,
            "config": deepcopy(config_used) if config_used else {},
            "reason": reason,
            "created_at": datetime.now().isoformat(),
        }
        self.current_state["simulation_version_history"][version_key].append(version_record)

        print(f"[Memory] 创建仿真新版本: {task_id} 方案{scheme_index} v{new_version} ({reason})")
        print(f"[Memory] 使用配置: {config_used}")

        return recorded_version

    def get_simulation_version_history(
        self, task_id: str, scheme_index: int
    ) -> List[Dict[str, Any]]:
        """获取方案的仿真版本历史"""
        version_key = f"{task_id}::{scheme_index}"
        return self.current_state.get("simulation_version_history", {}).get(version_key, [])

    # ==================== 仿真结果记录（新增）====================

    @synchronized
    def record_simulation_task(
        self,
        scheme_index: int,
        analysis_type: str,
        target_task: str,
        completed_steps: List[str],
        status: str,
        config_used: Dict[str, Any],
        task_id: str = None,
        version: int = None,
        performance_data: Optional[Dict[str, Any]] = None,
        visualization_path: Optional[str] = None,
        visualization_url: Optional[str] = None,
        run_id: Optional[str] = None,
        turn_id: Optional[str] = None,
    ):
        """
        记录仿真任务执行

        Args:
            scheme_index: 方案索引
            analysis_type: "cfd" 或 "structural"
            target_task: 目标任务
            completed_steps: 已完成的步骤
            status: 状态 ("success", "partial", "cancelled", "stopped", "failed")
            config_used: 使用的配置
            task_id: 设计任务ID（默认使用活跃任务）
            version: 方案版本（默认使用当前版本）
            performance_data: 性能数据
            visualization_path: 可视化路径
            visualization_url: 交互式可视化地址
            run_id: 关联的受管工程运行 ID
            turn_id: 归属的对话轮次 ID
        """
        if task_id is None:
            task_id = self.get_active_task_id()

        if version is None and task_id:
            version = self.get_current_scheme_version(task_id, scheme_index)

        # 存储仿真结果
        result_key = f"{task_id}::{scheme_index}::v{version}::{analysis_type}"
        resolved_run_id = validate_run_id(run_id) if run_id is not None else None

        self.current_state["simulation_results"][result_key] = {
            "timestamp": datetime.now().isoformat(),
            "status": status,
            "completed_steps": completed_steps,
            "config_used": deepcopy(config_used),
            "performance": performance_data,
            "visualization_path": visualization_path,
            "visualization_url": visualization_url,
            "run_id": resolved_run_id,
        }

        # 添加到任务执行历史
        execution_record = {
            "task_type": "simulate",
            "timestamp": datetime.now().isoformat(),
            "request": {
                "task_id": task_id,
                "scheme_index": scheme_index,
                "version": version,
                "analysis_type": analysis_type,
                "target_task": target_task,
                "config": deepcopy(config_used),
            },
            "result": {
                "status": status,
                "completed_steps": completed_steps,
                "performance": performance_data,
                "run_id": resolved_run_id,
            },
        }
        if turn_id is not None:
            execution_record["turn_id"] = turn_id
        self.task_executions.append(execution_record)

        # 添加系统事件
        analysis_names = {"cfd": "CFD仿真", "structural": "结构强度分析"}
        status_emoji = {"success": "✅", "stopped": "⏸️", "failed": "❌"}.get(status, "")

        self.add_system_event(
            "task_completed",
            f"{status_emoji} {analysis_names.get(analysis_type)}（方案{scheme_index} v{version}）"
            f"执行了 {' → '.join(completed_steps)}，状态={status}",
            turn_id=turn_id,
        )

    @synchronized
    def record_characteristic_task(
        self,
        scheme_index: int,
        status: str,
        config_used: Dict[str, Any],
        speed_results: Optional[Dict[str, Any]] = None,
        surge_margin: Optional[float] = None,
        multi_speed_plot: Optional[str] = None,
        multi_speed_csv: Optional[str] = None,
        task_id: str = None,
        version: int = None,
        turn_id: Optional[str] = None,
    ):
        """
        记录特性线计算任务执行

        Args:
            scheme_index: 方案索引
            status: 状态 ("success", "stopped", "failed")
            config_used: 使用的配置（转速列表、压力步长等）
            speed_results: 各转速的特性线数据 {speed_frac: {data, num_points, ...}}
            surge_margin: 喘振裕度 (%)
            multi_speed_plot: 多转速特性线图路径
            multi_speed_csv: 多转速特性线CSV路径
            task_id: 设计任务ID（默认使用活跃任务）
            version: 方案版本（默认使用当前版本）
            turn_id: 归属的对话轮次 ID
        """
        if task_id is None:
            task_id = self.get_active_task_id()

        if version is None and task_id:
            version = self.get_current_scheme_version(task_id, scheme_index)

        # 结果键必须包含设计任务身份，避免两个任务的同方案/同版本互相覆盖。
        char_key = _task_scheme_version_key(task_id, scheme_index, version)

        # 提取各转速的性能摘要 + 保留完整工况点数据（供LLM分析）
        speed_summary = {}
        if speed_results:
            for speed_frac, sdata in speed_results.items():
                if not isinstance(sdata, dict):
                    continue
                # ★ 保存完整的工况点数据（每个点~4个数值×12点=48值，数据量很小）
                operating_points = sdata.get("data", [])

                # 从工况点数据中自动计算性能范围（兜底逻辑）
                mass_flow_range = sdata.get("MassOut_range")
                efficiency_range = sdata.get("IsEff2_range")
                pressure_ratio_range = sdata.get("PressRatio_range")
                if operating_points and not mass_flow_range:
                    flows = [d.get("MassOut", 0) for d in operating_points if isinstance(d, dict)]
                    prs = [
                        d.get("PressRatio", 0) for d in operating_points if isinstance(d, dict)
                    ]
                    effs = [d.get("IsEff2", 0) for d in operating_points if isinstance(d, dict)]
                    if flows:
                        mass_flow_range = [round(min(flows), 4), round(max(flows), 4)]
                    if prs:
                        pressure_ratio_range = [round(min(prs), 4), round(max(prs), 4)]
                    if effs:
                        efficiency_range = [round(min(effs), 4), round(max(effs), 4)]

                speed_summary[str(speed_frac)] = {
                    "status": str(
                        sdata.get("status")
                        or ("success" if sdata.get("success") is True else "failed")
                    ),
                    "success": sdata.get("success") is True,
                    "usable": sdata.get("usable") is True,
                    "stop_reasons": deepcopy(sdata.get("stop_reasons") or {}),
                    "num_points": sdata.get("num_points", len(operating_points)),
                    "pressure_range": sdata.get("pressure_range", []),
                    "csv_file": sdata.get("csv_file"),
                    "plot_file": sdata.get("plot_file"),
                    # 保存关键性能范围
                    "MassOut_range": mass_flow_range,
                    "IsEff2_range": efficiency_range,
                    "PressRatio_range": pressure_ratio_range,
                    # ★ 保存完整工况点数据，供LLM直接分析
                    "operating_points": operating_points,
                }

        self.current_state["characteristic_results"][char_key] = {
            "timestamp": datetime.now().isoformat(),
            "status": status,
            "task_id": task_id,
            "scheme_index": scheme_index,
            "version": version,
            "config_used": deepcopy(config_used),
            "speed_results": speed_summary,
            "surge_margin": surge_margin,
            "multi_speed_plot": multi_speed_plot,
            "multi_speed_csv": multi_speed_csv,
        }

        # 添加到任务执行历史
        execution_record = {
            "task_type": "characteristic",
            "timestamp": datetime.now().isoformat(),
            "request": {
                "task_id": task_id,
                "scheme_index": scheme_index,
                "version": version,
                "config": deepcopy(config_used),
            },
            "result": {
                "status": status,
                "surge_margin": surge_margin,
                "num_speeds": len(speed_summary) if speed_summary else 0,
                "multi_speed_plot": multi_speed_plot,
            },
        }
        if turn_id is not None:
            execution_record["turn_id"] = turn_id
        self.task_executions.append(execution_record)

        # 添加系统事件
        status_emoji = {
            "success": "✅",
            "partial": "⚠️",
            "cancelled": "⏸️",
            "stopped": "⏸️",
            "failed": "❌",
        }.get(status, "")
        margin_str = (
            f"，喘振裕度={_safe_fmt(surge_margin, '.2f')}%" if surge_margin is not None else ""
        )
        self.add_system_event(
            "task_completed",
            f"{status_emoji} 特性线计算（方案{scheme_index} v{version}）"
            f"共{len(speed_summary)}个转速{margin_str}，状态={status}",
            turn_id=turn_id,
        )

        # 自动更新性能对比表
        self.update_performance_comparison(scheme_index, version, task_id)

    @synchronized
    def update_performance_comparison(
        self, scheme_index: int, version: int = None, task_id: str = None
    ):
        """
        更新指定方案的性能对比汇总表

        汇聚 ML预测、CFD仿真、结构分析、特性线 四类数据到统一结构，
        便于 LLM 进行跨方案对比分析。

        Args:
            scheme_index: 方案索引
            version: 方案版本（默认使用当前版本）
            task_id: 设计任务ID（默认使用活跃任务）
        """
        if task_id is None:
            task_id = self.get_active_task_id()
        if version is None and task_id:
            version = self.get_current_scheme_version(task_id, scheme_index)
        if version is None:
            version = 1  # 兜底默认版本

        comp_key = _task_scheme_version_key(task_id, scheme_index, version)
        comparison = self.current_state["performance_comparison"].get(comp_key, {})

        # 1. ML预测值
        eval_results = self.current_state.get("evaluation_results")
        if eval_results and isinstance(eval_results, dict):
            scheme_eval = eval_results.get(str(scheme_index)) or eval_results.get(scheme_index)
            if scheme_eval and isinstance(scheme_eval, dict):
                perf = scheme_eval.get("performance", scheme_eval)
                comparison["ml_prediction"] = {
                    "MassOut": perf.get("MassOut"),
                    "IsEff2": perf.get("IsEff2"),
                    "PressRatio": perf.get("PressRatio"),
                    "source": "ML代理模型预测",
                }

        # 2. CFD仿真真实值
        cfd_data = _task_scoped_metric(
            self.current_state,
            "cfd_performance",
            task_id,
            scheme_index,
            version,
            "cfd",
        )
        if cfd_data:
            if isinstance(cfd_data, dict):
                comparison["cfd_result"] = {**cfd_data, "source": "CFD求解器真实计算"}
            elif isinstance(cfd_data, str):
                comparison["cfd_result"] = {"raw_text": cfd_data, "source": "CFD求解器真实计算"}

        # 3. 结构强度
        struct_data = _task_scoped_metric(
            self.current_state,
            "structural_stress",
            task_id,
            scheme_index,
            version,
            "structural",
        )
        if struct_data:
            if isinstance(struct_data, dict):
                comparison["structural"] = {**struct_data, "source": "结构强度分析"}
            elif isinstance(struct_data, str):
                comparison["structural"] = {"raw_text": struct_data, "source": "结构强度分析"}

        # 4. 特性线数据
        char_data = _task_scoped_result(
            self.current_state.get("characteristic_results", {}),
            task_id,
            scheme_index,
            version,
        )
        if char_data:
            char_entry = {
                "surge_margin": char_data.get("surge_margin"),
                "num_speeds": len(char_data.get("speed_results", {})),
                "speed_fractions": list(char_data.get("speed_results", {}).keys()),
                "multi_speed_plot": char_data.get("multi_speed_plot"),
                "multi_speed_csv": char_data.get("multi_speed_csv"),
                "source": "特性线计算(CFD)",
            }
            # ★ 从设计转速(1.0)的工况点中提取设计点性能
            design_speed = char_data.get("speed_results", {}).get("1.0", {})
            op_pts = design_speed.get("operating_points", [])
            if op_pts:
                mid_idx = len(op_pts) // 2
                design_pt = op_pts[mid_idx] if isinstance(op_pts[mid_idx], dict) else {}
                if design_pt:
                    char_entry["design_point_MassOut"] = design_pt.get("MassOut")
                    char_entry["design_point_IsEff2"] = design_pt.get("IsEff2")
                    char_entry["design_point_PressRatio"] = design_pt.get("PressRatio")
            # 性能范围
            char_entry["MassOut_range"] = design_speed.get("MassOut_range")
            char_entry["PressRatio_range"] = design_speed.get("PressRatio_range")
            char_entry["IsEff2_range"] = design_speed.get("IsEff2_range")
            comparison["characteristic"] = char_entry

        comparison.update(
            {
                "task_id": task_id,
                "scheme_index": scheme_index,
                "version": version,
                "last_updated": datetime.now().isoformat(),
            }
        )
        self.current_state["performance_comparison"][comp_key] = comparison

    def _generate_comparison_summary(self) -> str:
        """
        生成跨方案性能对比 Markdown 表格，供 LLM 分析使用

        Returns:
            Markdown 格式的对比表，如果没有数据则返回空字符串
        """
        comparisons = self.current_state.get("performance_comparison", {})
        if not comparisons:
            return ""

        parts = ["## 跨方案性能对比汇总"]
        parts.append(
            "\n> 以下汇总了各方案在 ML预测、CFD仿真、结构分析、特性线计算 等维度的关键性能指标。"
        )

        # 构建表头
        header = "| 方案 | 数据来源 | 流量 | 效率 | 压比 | 喘振裕度 | 最大应力 |"
        separator = "|------|----------|------|------|------|----------|----------|"
        rows = []
        char_lines = []  # 特性线完整工况点数据（附在对比表后面）

        for comp_key in sorted(comparisons.keys()):
            comp = comparisons[comp_key]
            task_id = comp.get("task_id")
            scheme_index = comp.get("scheme_index")
            version = comp.get("version")
            if scheme_index is not None and version is not None:
                label = f"方案{scheme_index} V{version}"
                if task_id:
                    label = f"{task_id} / {label}"
            else:
                label = comp_key.replace("_", " ").replace("scheme", "方案").replace("v", "V")

            # ML预测行
            ml = comp.get("ml_prediction", {})
            if ml:
                rows.append(
                    f"| {label} | ML预测 | "
                    f"{_safe_fmt(ml.get('MassOut'))} | "
                    f"{_safe_fmt(ml.get('IsEff2'))} | "
                    f"{_safe_fmt(ml.get('PressRatio'))} | "
                    f"- | - |"
                )

            # CFD仿真行
            cfd = comp.get("cfd_result", {})
            if cfd and not cfd.get("raw_text"):
                rows.append(
                    f"| {label} | CFD仿真 | "
                    f"{_safe_fmt(cfd.get('MassOut'))} | "
                    f"{_safe_fmt(cfd.get('IsEff2'))} | "
                    f"{_safe_fmt(cfd.get('PressRatio'))} | "
                    f"- | - |"
                )

            # 特性线行（★ 输出全部工况点数据）
            char = comp.get("characteristic", {})
            if char:
                margin = char.get("surge_margin")
                margin_str = f"{_safe_fmt(margin, '.2f')}%" if margin is not None else "N/A"
                rows.append(f"| {label} | 特性线(CFD) | - | - | - | {margin_str} | - |")

                # 输出完整特性线工况点表格
                char_detail = self.current_state.get("characteristic_results", {}).get(comp_key, {})
                speed_results = char_detail.get("speed_results", {})
                for spd_key, sdata in sorted(speed_results.items(), key=lambda x: float(x[0])):
                    op_pts = sdata.get("operating_points", [])
                    if op_pts:
                        char_lines.append(
                            f"\n**{label} 特性线 (转速{spd_key}, {len(op_pts)}个工况点, 喘振裕度={margin_str}):**"
                        )
                        char_lines.append("| 背压[Pa] | 流量[kg/s] | 压比 | 效率 |")
                        char_lines.append("|----------|-----------|------|------|")
                        for pt in op_pts:
                            if isinstance(pt, dict):
                                bp = _safe_fmt(pt.get("BackPressure", "N/A"))
                                mf = _safe_fmt(pt.get("MassOut", "N/A"), ".4f")
                                pr = _safe_fmt(pt.get("PressRatio", "N/A"), ".4f")
                                ef = _safe_fmt(pt.get("IsEff2", "N/A"), ".4f")
                                char_lines.append(f"| {bp} | {mf} | {pr} | {ef} |")

            # 结构分析行
            struct = comp.get("structural", {})
            if struct and not struct.get("raw_text"):
                max_stress = struct.get("max_von_mises_stress", struct.get("max_stress"))
                stress_str = _safe_fmt(max_stress) if max_stress else "N/A"
                rows.append(f"| {label} | 结构分析 | - | - | - | - | {stress_str} |")

        if rows:
            parts.append(header)
            parts.append(separator)
            parts.extend(rows)
        else:
            parts.append("\n（尚无可对比的性能数据）")

        # 附加特性线完整工况点数据
        if char_lines:
            parts.append("\n### 特性线完整工况点数据（供对比分析）")
            parts.extend(char_lines)

        return "\n".join(parts)

    def get_simulation_result(
        self, task_id: str, scheme_idx: int, version: int, analysis_type: str
    ) -> Optional[Dict[str, Any]]:
        """获取仿真结果"""
        result_key = f"{task_id}::{scheme_idx}::v{version}::{analysis_type}"
        return self.current_state.get("simulation_results", {}).get(result_key)

    def get_latest_simulation_result(
        self, task_id: str, scheme_idx: int, analysis_type: str
    ) -> Optional[Dict[str, Any]]:
        """获取最新版本的仿真结果"""
        current_version = self.get_current_scheme_version(task_id, scheme_idx)

        # 从当前版本开始向前查找
        for v in range(current_version, 0, -1):
            result = self.get_simulation_result(task_id, scheme_idx, v, analysis_type)
            if result:
                return result

        return None

    # ==================== 任务执行记录（保持原有功能）====================


__all__ = ["VersioningMixin"]
