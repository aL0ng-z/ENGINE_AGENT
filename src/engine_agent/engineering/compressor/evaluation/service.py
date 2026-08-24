"""ViT 叶片性能代理模型推理。"""

from __future__ import annotations

from dataclasses import dataclass
import os
import threading
from typing import Any, List, MutableMapping, Protocol, Tuple

import numpy as np
import torch

from ..models.vit import ViT as PViT
from ..models.assets import ModelAssetLoader

_RESULT_NAMES = (
    "mass flow rate（预测流量[kg/s]）",
    "isentropic efficiency（预测等熵效率[-]）",
    "total pressure ratio（预测总压比[-]）",
)
CacheKey = Tuple[str, Tuple[Tuple[str, int], ...]]


class RuntimeProtocol(Protocol):
    config: Any
    model_loader: ModelAssetLoader
    evaluation_cache: MutableMapping[CacheKey, tuple]
    evaluation_lock: threading.RLock


class ExecutionContextProtocol(Protocol):
    def report(self, **event: Any) -> None: ...

    def check_cancelled(self) -> None: ...


@dataclass(frozen=True)
class EvaluationSession:
    """一次评估工作流复用的模型依赖、缓存和计算设备。"""

    model_loader: ModelAssetLoader
    model_dir: str
    cache: MutableMapping[CacheKey, tuple]
    cache_lock: threading.RLock
    device: str


def _mps_is_available() -> bool:
    try:
        return bool(
            hasattr(torch.backends, "mps")
            and torch.backends.mps.is_available()
            and torch.backends.mps.is_built()
        )
    except Exception:
        return False


def get_device() -> str:
    """按 CUDA > MPS > CPU 的顺序选择推理设备。"""
    if torch.cuda.is_available():
        return "cuda"
    if _mps_is_available():
        return "mps"
    return "cpu"


def resolve_device(device: str | None = None) -> str:
    """解析并校验推理设备；自动模式明确优先使用 CUDA。"""

    if device is None:
        return get_device()
    if not isinstance(device, str):
        raise ValueError("device 只能是 cpu、cuda 或 mps")
    normalized = device.strip().lower()
    if normalized not in {"cpu", "cuda", "mps"}:
        raise ValueError("device 只能是 cpu、cuda 或 mps")
    if normalized == "cuda" and not torch.cuda.is_available():
        raise RuntimeError("显式请求 CUDA，但当前 PyTorch/CUDA 运行时不可用")
    if normalized == "mps" and not _mps_is_available():
        raise RuntimeError("显式请求 MPS，但当前 PyTorch/MPS 运行时不可用")
    return normalized


def resolve_evaluation_session(
    *,
    runtime: RuntimeProtocol | None = None,
    model_loader: ModelAssetLoader | None = None,
    model_dir: str | os.PathLike[str] | None = None,
    cache: MutableMapping[CacheKey, tuple] | None = None,
    cache_lock: threading.RLock | None = None,
    device: str | None = None,
    local_cache_fallback: bool = False,
) -> EvaluationSession:
    """显式解析评估依赖，并可为简化 runtime 建立调用级缓存。"""

    loader = model_loader if model_loader is not None else getattr(runtime, "model_loader", None)
    runtime_config = getattr(runtime, "config", None)
    runtime_model_dir = getattr(runtime_config, "model_dir", None)
    resolved_model_dir = model_dir if model_dir is not None else runtime_model_dir
    runtime_cache = getattr(runtime, "evaluation_cache", None)
    runtime_lock = getattr(runtime, "evaluation_lock", None)
    resolved_cache = cache if cache is not None else runtime_cache
    resolved_lock = cache_lock if cache_lock is not None else runtime_lock

    # 缓存和锁必须成对复用。任一缺失时均使用本次工作流独占的一对对象，
    # 避免用不同的锁保护 runtime 中同一个共享字典。
    if local_cache_fallback and (resolved_cache is None or resolved_lock is None):
        resolved_cache = {}
        resolved_lock = threading.RLock()

    missing = []
    if loader is None:
        missing.append("model_loader")
    if resolved_model_dir is None:
        missing.append("model_dir")
    if resolved_cache is None:
        missing.append("evaluation_cache")
    if resolved_lock is None:
        missing.append("evaluation_lock")
    if missing:
        raise RuntimeError("performance evaluation missing dependencies: " + ", ".join(missing))

    return EvaluationSession(
        model_loader=loader,
        model_dir=os.fspath(resolved_model_dir),
        cache=resolved_cache,
        cache_lock=resolved_lock,
        device=resolve_device(device),
    )


def _model_paths(
    model_dir: str | os.PathLike[str],
    *,
    checkpoint_path: str | os.PathLike[str] | None = None,
    geometry_path: str | os.PathLike[str] | None = None,
    label_path: str | os.PathLike[str] | None = None,
) -> Tuple[str, str, str]:
    configured_model_dir = os.fspath(model_dir)
    return (
        (
            os.fspath(checkpoint_path)
            if checkpoint_path is not None
            else os.path.join(configured_model_dir, "best_model_in_testdataset.pth")
        ),
        (
            os.fspath(geometry_path)
            if geometry_path is not None
            else os.path.join(configured_model_dir, "parameter_geometry_5200.npy")
        ),
        (
            os.fspath(label_path)
            if label_path is not None
            else os.path.join(configured_model_dir, "label_5200.npy")
        ),
    )


def _cache_key(
    device: str,
    *,
    loader: ModelAssetLoader,
    model_dir: str | os.PathLike[str],
    checkpoint_path: str | os.PathLike[str] | None = None,
    geometry_path: str | os.PathLike[str] | None = None,
    label_path: str | os.PathLike[str] | None = None,
) -> CacheKey:
    paths = _model_paths(
        model_dir,
        checkpoint_path=checkpoint_path,
        geometry_path=geometry_path,
        label_path=label_path,
    )
    signatures = loader.signature(paths)
    return device, signatures


def clear_model_cache(runtime: RuntimeProtocol) -> None:
    """清除进程内模型缓存，供模型热更新或测试使用。"""
    cache = getattr(runtime, "evaluation_cache", None)
    cache_lock = getattr(runtime, "evaluation_lock", None)
    if cache is None or cache_lock is None:
        raise RuntimeError(
            "performance evaluation missing dependencies: evaluation_cache, evaluation_lock"
        )
    with cache_lock:
        cache.clear()


def _load_resources(
    device: str,
    *,
    loader: ModelAssetLoader,
    model_dir: str | os.PathLike[str],
    cache: MutableMapping[CacheKey, tuple],
    cache_lock: threading.RLock,
    checkpoint_path: str | os.PathLike[str] | None = None,
    geometry_path: str | os.PathLike[str] | None = None,
    label_path: str | os.PathLike[str] | None = None,
):
    """按设备缓存模型和归一化张量，避免优化每代重复加载权重。"""
    key = _cache_key(
        device,
        loader=loader,
        model_dir=model_dir,
        checkpoint_path=checkpoint_path,
        geometry_path=geometry_path,
        label_path=label_path,
    )
    with cache_lock:
        cached = cache.get(key)
        if cached is not None:
            return cached

        resolved_checkpoint, resolved_geometry, resolved_labels = _model_paths(
            model_dir,
            checkpoint_path=checkpoint_path,
            geometry_path=geometry_path,
            label_path=label_path,
        )
        geometry = loader.load_numpy(resolved_geometry)
        labels = loader.load_numpy(resolved_labels)
        if geometry.ndim != 2 or geometry.shape[1] != 21:
            raise ValueError(f"几何归一化数据形状必须为 (n, 21)，实际为 {geometry.shape}")
        if labels.ndim != 2 or labels.shape[1] < 3:
            raise ValueError(f"性能标签数据形状必须为 (n, >=3)，实际为 {labels.shape}")
        if not np.isfinite(geometry).all() or not np.isfinite(labels[:, :3]).all():
            raise ValueError("模型归一化数据包含 NaN 或无穷值")

        geometry_min = geometry.min(axis=0)
        geometry_max = geometry.max(axis=0)
        label_min = labels[:, :3].min(axis=0)
        label_max = labels[:, :3].max(axis=0)
        if np.any(geometry_max <= geometry_min) or np.any(label_max <= label_min):
            raise ValueError("模型归一化数据存在零范围列")

        model = PViT(
            lenth=1,
            channels=21,
            num_classes=3,
            dim=256,
            depth=14,
            heads=12,
            mlp_dim=256,
            dropout=0.085,
            emb_dropout=0.072,
            dim_head=256,
        )
        # weights_only=True 禁止 checkpoint 反序列化任意 Python 对象。
        checkpoint = loader.load_torch(resolved_checkpoint, map_location=device)
        if isinstance(checkpoint, dict) and "state_dict" in checkpoint:
            checkpoint = checkpoint["state_dict"]
        model.load_state_dict(checkpoint)
        model.to(device)
        model.eval()

        resources = (
            model,
            torch.as_tensor(geometry_min, dtype=torch.float32, device=device),
            torch.as_tensor(geometry_max, dtype=torch.float32, device=device),
            torch.as_tensor(label_min, dtype=torch.float32, device=device),
            torch.as_tensor(label_max, dtype=torch.float32, device=device),
        )
        # 只保留当前版本资产，避免模型文件热更新后旧模型长期占用显存。
        cache.clear()
        cache[key] = resources
        return resources


def _validate_design_params(design_params: List[List[float]]) -> np.ndarray:
    try:
        array = np.asarray(design_params, dtype=np.float32)
    except (TypeError, ValueError) as exc:
        raise ValueError("design_paras 必须是数值二维列表") from exc
    if array.ndim != 2 or array.shape[0] < 1 or array.shape[1] != 21:
        raise ValueError(f"design_paras 形状必须为 (n, 21)，实际为 {array.shape}")
    if not np.isfinite(array).all():
        raise ValueError("design_paras 不能包含 NaN 或无穷值")
    return array


def predict_performance_batch_raw(
    design_paras: List[List[float]],
    verbose: bool = True,
    *,
    runtime: RuntimeProtocol | None = None,
    context: ExecutionContextProtocol | None = None,
    model_loader: ModelAssetLoader | None = None,
    model_dir: str | os.PathLike[str] | None = None,
    cache: MutableMapping[CacheKey, tuple] | None = None,
    cache_lock: threading.RLock | None = None,
    device: str | None = None,
    checkpoint_path: str | os.PathLike[str] | None = None,
    geometry_path: str | os.PathLike[str] | None = None,
    label_path: str | os.PathLike[str] | None = None,
) -> np.ndarray:
    """批量预测并返回未舍入的 ``(N, 3)`` 性能数组。"""
    design_array = _validate_design_params(design_paras)
    session = resolve_evaluation_session(
        runtime=runtime,
        model_loader=model_loader,
        model_dir=model_dir,
        cache=cache,
        cache_lock=cache_lock,
        device=device,
    )
    if context is not None:
        context.check_cancelled()

    if verbose:
        print(f"\n{'=' * 70}")
        print("🚀 [性能评估任务] 开始")
        print(f"  • 评估设计数: {design_array.shape[0]}")
        print("  • 参数维度: 21")
        print(f"  • 计算设备: {session.device.upper()}")

    model, geometry_min, geometry_max, label_min, label_max = _load_resources(
        session.device,
        loader=session.model_loader,
        model_dir=session.model_dir,
        cache=session.cache,
        cache_lock=session.cache_lock,
        checkpoint_path=checkpoint_path,
        geometry_path=geometry_path,
        label_path=label_path,
    )
    design_tensor = torch.as_tensor(design_array, dtype=torch.float32, device=session.device)

    with torch.inference_mode():
        normalized = (design_tensor - geometry_min) / (geometry_max - geometry_min)
        prediction = model(normalized.reshape(-1, 21, 1))
        prediction = prediction * (label_max - label_min) + label_min
        prediction_array = prediction.cpu().numpy()

    if context is not None:
        context.check_cancelled()

    if verbose:
        for index, row in enumerate(prediction_array[:3], start=1):
            print(
                f"  设计 #{index}: 流量={row[0]:.3f} kg/s, " f"效率={row[1]:.3f}, 压比={row[2]:.3f}"
            )
        if design_array.shape[0] > 3:
            print(f"  ... 共 {design_array.shape[0]} 个设计")
        print(f"{'=' * 70}\n")

    return prediction_array


def blade_performance_evaluation(
    design_paras: List[List[float]],
    verbose: bool = True,
    *,
    runtime: RuntimeProtocol | None = None,
    context: ExecutionContextProtocol | None = None,
    model_loader: ModelAssetLoader | None = None,
    model_dir: str | os.PathLike[str] | None = None,
    cache: MutableMapping[CacheKey, tuple] | None = None,
    cache_lock: threading.RLock | None = None,
    device: str | None = None,
) -> dict:
    """批量预测流量、等熵效率和总压比，保持既有三位小数合同。"""

    prediction_array = predict_performance_batch_raw(
        design_paras,
        verbose=verbose,
        runtime=runtime,
        context=context,
        model_loader=model_loader,
        model_dir=model_dir,
        cache=cache,
        cache_lock=cache_lock,
        device=device,
    )
    result = {}
    for index, row in enumerate(prediction_array, start=1):
        result[f"第{index}个设计性能结果"] = {
            name: round(float(row[column]), 3) for column, name in enumerate(_RESULT_NAMES)
        }
    return result
