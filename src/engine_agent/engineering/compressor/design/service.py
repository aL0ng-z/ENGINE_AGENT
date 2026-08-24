# from agents import function_tool  # LangGraph版本不需要
from collections.abc import Callable, MutableMapping
import os
import math
import threading
from typing import Any, Protocol

import torch
import numpy as np
from ..contracts import BLADE_PARAMETER_BOUNDS
from ..evaluation.service import predict_performance_batch_raw, resolve_evaluation_session
from ..models.diffusion_unet import UNet1D
from ..models.prior_unet import UNet1D as Prior_UNet
from ..models.assets import ModelAssetLoader
from ..contracts import validate_task_id

RANK_FLOW_TOLERANCE = 0.5
RANK_PRESSURE_RATIO_TOLERANCE = 0.05


class RuntimeProtocol(Protocol):
    config: Any
    model_loader: ModelAssetLoader
    geometry_artifact_writer: Callable[..., str]
    evaluation_cache: MutableMapping[Any, tuple]
    evaluation_lock: threading.RLock


class ExecutionContextProtocol(Protocol):
    def report(self, **event: Any) -> None: ...

    def check_cancelled(self) -> None: ...


ProgressReporter = Callable[[dict[str, Any]], None]


def rank_generated_candidates(
    candidates: np.ndarray,
    predictions: np.ndarray,
    *,
    target_flow: float,
    target_pressure_ratio: float,
    top_k: int,
) -> tuple[np.ndarray, np.ndarray, list[dict[str, float | int]]]:
    """按流量/压比容差偏差与效率次序稳定选择生成候选。"""

    candidate_array = np.asarray(candidates, dtype=float)
    prediction_array = np.asarray(predictions, dtype=float)
    if candidate_array.ndim != 2 or candidate_array.shape[1] != 21:
        raise ValueError(f"候选设计形状必须为 (N, 21)，实际为 {candidate_array.shape}")
    if prediction_array.shape != (candidate_array.shape[0], 3):
        raise ValueError(
            "预测性能形状必须为 (N, 3)，"
            f"实际为 {prediction_array.shape}，候选数为 {candidate_array.shape[0]}"
        )
    if not np.isfinite(candidate_array).all() or not np.isfinite(prediction_array).all():
        raise ValueError("候选设计或预测性能包含 NaN/无穷值")
    if not 1 <= top_k <= candidate_array.shape[0]:
        raise ValueError("top_k 必须位于有效候选数量范围内")

    ranking = []
    for index, predicted in enumerate(prediction_array):
        flow_error = abs(float(predicted[0]) - target_flow) / RANK_FLOW_TOLERANCE
        pressure_ratio_error = (
            abs(float(predicted[2]) - target_pressure_ratio) / RANK_PRESSURE_RATIO_TOLERANCE
        )
        ranking.append(
            {
                "index": index,
                "score": flow_error + pressure_ratio_error,
                "flow_error_normalized": flow_error,
                "pressure_ratio_error_normalized": pressure_ratio_error,
                "efficiency": float(predicted[1]),
            }
        )
    ranking.sort(
        key=lambda row: (round(float(row["score"]), 6), -float(row["efficiency"]), row["index"])
    )
    selected = ranking[:top_k]
    indices = np.asarray([int(row["index"]) for row in selected], dtype=int)
    return candidate_array[indices], prediction_array[indices], selected


def _report_progress(
    stage: str,
    progress: float,
    message: str = "",
    *,
    context: ExecutionContextProtocol | None,
    reporter: ProgressReporter | None,
) -> None:
    """向本次调用的 context/reporter 报告进度，不保留进程级状态。"""

    event = {"stage": stage, "progress": progress, "message": message}
    if context is not None:
        context.report(**event)
    elif reporter is not None:
        reporter(event)


def _resolve_dependencies(
    runtime: RuntimeProtocol | None,
    *,
    model_loader: ModelAssetLoader | None,
    model_dir: str | os.PathLike[str] | None,
    geometry_artifact_writer: Callable[..., str] | None,
) -> tuple[ModelAssetLoader, str, Callable[..., str] | None]:
    loader = model_loader or (runtime.model_loader if runtime is not None else None)
    resolved_model_dir = model_dir or (runtime.config.model_dir if runtime is not None else None)
    writer = geometry_artifact_writer or (
        runtime.geometry_artifact_writer if runtime is not None else None
    )
    if loader is None or resolved_model_dir is None:
        raise RuntimeError(
            "blade design requires an explicit compressor runtime or model dependencies"
        )
    return loader, os.fspath(resolved_model_dir), writer


def blade_design(
    flow_rate: float,
    efficiency: float,
    pressure_ratio: float,
    generative_model_path: str = None,
    prior_model_path: str = None,
    predictor_model_path: str = None,
    design_paras_path: str = None,
    performance_paras_path: str = None,
    save_path: bool = True,
    batch_size: int = 150,
    timesteps: int = 500,
    top_k: int = 1,
    device: str = None,
    design_task_id: str | None = None,
    *,
    runtime: RuntimeProtocol | None = None,
    context: ExecutionContextProtocol | None = None,
    reporter: ProgressReporter | None = None,
    model_loader: ModelAssetLoader | None = None,
    model_dir: str | os.PathLike[str] | None = None,
    geometry_artifact_writer: Callable[..., str] | None = None,
) -> dict:
    """
    基于目标性能参数生成最优涡轮叶片几何设计（返回Top-k个设计方案），每个设计包含21个参数，分为叶根、叶中、叶尖三部分。

    **参数说明**:
    - flow_rate (float): 目标流量（单位: kg/s）
    - efficiency (float): 目标等熵效率（范围: 0-1，典型值: 0.85）
    - pressure_ratio (float): 目标压比（必须>1，典型值: 1.5）
    - generative_model_path (str): 扩散模型路径（默认: 'pre_guide_15200.pth'）
    - prior_model_path (str): 先验模型路径（默认: 'prior_parameters_guide_15200.pth'）
    - predictor_model_path (str): 性能预测模型路径（默认: 'best_model_in_testdataset.pth'）
    - design_paras_path (str): 设计参数基准文件（.npy格式）
    - performance_paras_path (str): 性能参数基准文件（.npy格式）
    - save_path (bool): 是否自动保存结果（默认: True）
    - batch_size (int): 每轮生成候选数（默认: 150）
    - timesteps (int): 扩散时间步数（默认: 500）
    - top_k (int): 设计方案数量（默认: 1）
    - device (str): 计算设备（'cuda'或'cpu'）

    **返回值** (dict):
    返回包含 `top_k` 个设计的字典，结构为：
    ```python
    {
        "第1个设计结果": {
            # 叶根区参数（0-6）
            "root_Angle_in": 值,  # 进口金属角（°）
            "root_Angle_out": 值,  # 出口金属角（°）
            "root_Chord": 值,  # 弦长（米）
            "root_THmax/CH": 值,  # 最大相对厚度（%）
            "root_THmaxP": 值,  # 最大厚度位置（0-1）
            "root_SWA": 值,  # 掠（米）
            "root_BOWA": 值,  # 弯（米）
            # 叶中区参数（7-13）...
            # 叶尖区参数（14-20）...
        },
        # 其他设计...
    }
    ```
    **单位说明**:
    - 角度: 度（°）
    - 长度: 米（m）
    - 厚度: 百分比（%）
    - 位置: 无量纲（0-1）
    """

    numeric_targets = {
        "flow_rate": flow_rate,
        "efficiency": efficiency,
        "pressure_ratio": pressure_ratio,
    }
    if any(
        not isinstance(v, (int, float)) or not math.isfinite(v) for v in numeric_targets.values()
    ):
        raise ValueError("性能目标必须是有限数值")
    if flow_rate <= 0:
        raise ValueError("flow_rate 必须大于 0")
    if not 0 < efficiency <= 1:
        raise ValueError("efficiency 必须位于 (0, 1] 区间")
    if pressure_ratio <= 1:
        raise ValueError("pressure_ratio 必须大于 1")
    if not isinstance(batch_size, int) or not 1 <= batch_size <= 10000:
        raise ValueError("batch_size 必须是 1-10000 的整数")
    if not isinstance(timesteps, int) or not 1 <= timesteps <= 5000:
        raise ValueError("timesteps 必须是 1-5000 的整数")
    if not isinstance(top_k, int) or not 1 <= top_k <= batch_size:
        raise ValueError("top_k 必须是 1-batch_size 的整数")
    if not isinstance(save_path, bool):
        raise ValueError("save_path 必须是布尔值")
    # 打印任务开始信息
    print(f"\n{'='*70}")
    print(f"🚀 [叶片设计任务] 开始")
    print(f"{'='*70}")

    loader, configured_model_dir, artifact_writer = _resolve_dependencies(
        runtime,
        model_loader=model_loader,
        model_dir=model_dir,
        geometry_artifact_writer=geometry_artifact_writer,
    )
    evaluation_session = resolve_evaluation_session(
        runtime=runtime,
        model_loader=loader,
        model_dir=configured_model_dir,
        device=device,
        local_cache_fallback=True,
    )
    device = evaluation_session.device
    _report_progress("start", 0, "叶片设计任务开始", context=context, reporter=reporter)

    # 自动模式由性能评估层统一按 CUDA > MPS > CPU 解析，并在本次任务内保持不变。
    if device == "mps":
        print(f"  ⚠️ 使用 Apple Silicon GPU (MPS)，如遇问题可手动指定 device='cpu'")

    print(f"📋 任务配置:")
    print(f"  • 目标流量: {flow_rate} kg/s")
    print(f"  • 目标效率: {efficiency}")
    print(f"  • 目标压比: {pressure_ratio}")
    print(f"  • 返回方案数: Top-{top_k}")
    print(f"  • 批量大小: {batch_size}")
    print(f"  • 扩散步数: {timesteps}")
    print(f"  • 计算设备: {device.upper()}")

    # Resolve defaults at call time so the bootstrap-injected model directory
    # is respected even when this algorithm module was imported earlier.
    if generative_model_path is None:
        generative_model_path = os.path.join(configured_model_dir, "pre_guide_15200.pth")
    if prior_model_path is None:
        prior_model_path = os.path.join(configured_model_dir, "prior_parameters_guide_15200.pth")
    if predictor_model_path is None:
        predictor_model_path = os.path.join(configured_model_dir, "best_model_in_testdataset.pth")
    if design_paras_path is None:
        design_paras_path = os.path.join(configured_model_dir, "parameter_geometry_5200.npy")
    if performance_paras_path is None:
        performance_paras_path = os.path.join(configured_model_dir, "label_5200.npy")

    # 构造性能向量并归一化
    target_performance = np.array([[flow_rate, efficiency, pressure_ratio]])
    required_assets = [
        generative_model_path,
        prior_model_path,
        predictor_model_path,
        design_paras_path,
        performance_paras_path,
    ]
    loader.signature(required_assets)

    performance_paras = loader.load_numpy(performance_paras_path)
    if performance_paras.ndim != 2 or performance_paras.shape[1] < 3:
        raise ValueError(f"性能归一化数据形状必须为 (n, >=3)，实际为 {performance_paras.shape}")
    perf_max = performance_paras.max(axis=0)[[0, 1, 2]]
    perf_min = performance_paras.min(axis=0)[[0, 1, 2]]
    if np.any(perf_max <= perf_min):
        raise ValueError("性能归一化数据存在零范围列")
    target_norm = (target_performance - perf_min) / (perf_max - perf_min)
    target_norm = np.clip(target_norm, 0.0, 1.0)

    # 加载设计参数归一化范围（用于反归一化）
    design_paras = loader.load_numpy(design_paras_path)
    if design_paras.ndim != 2 or design_paras.shape[1] != 21:
        raise ValueError(f"设计归一化数据形状必须为 (n, 21)，实际为 {design_paras.shape}")
    design_max = design_paras.max(axis=0)
    design_min = design_paras.min(axis=0)
    if np.any(design_max <= design_min):
        raise ValueError("设计归一化数据存在零范围列")

    # 噪声调度器
    def linear_beta_schedule(timesteps, beta_start=1e-4, beta_end=0.02):
        return torch.linspace(beta_start, beta_end, timesteps)

    betas = linear_beta_schedule(timesteps).to(device)
    alphas = 1 - betas
    alphas_cumprod = torch.cumprod(alphas, dim=0)

    # 加载可信的 state_dict；weights_only=True 禁止任意对象反序列化。
    print(f"\n📦 加载深度学习模型...")
    _report_progress(
        "loading_models", 5, "正在加载深度学习模型...", context=context, reporter=reporter
    )

    print(f"  [1/2] 加载扩散生成模型 (UNet)...")
    _report_progress(
        "loading_models", 10, "加载扩散生成模型 (UNet)...", context=context, reporter=reporter
    )
    generative_model = UNet1D(input_dim=42, time_embed_dim=256, condition_dim=3).to(device)
    generative_model.load_state_dict(loader.load_torch(generative_model_path, map_location=device))
    generative_model.eval()
    print(f"      ✅ UNet模型加载完成")

    print(f"  [2/2] 加载先验预测模型 (Prior-UNet)...")
    _report_progress(
        "loading_models", 15, "加载先验预测模型 (Prior-UNet)...", context=context, reporter=reporter
    )
    prior_model = Prior_UNet(input_dim=3).to(device)
    prior_model.load_state_dict(loader.load_torch(prior_model_path, map_location=device))
    prior_model.eval()
    print(f"      ✅ Prior-UNet模型加载完成")

    print(f"✅ 生成模型加载完成！")
    _report_progress("loading_models", 25, "生成模型加载完成", context=context, reporter=reporter)

    # 条件采样（带进度显示）
    def sample(model, model1, condition, shape, timesteps, alphas, alphas_cumprod, betas, device):
        print(f"\n{'='*70}")
        print(f"🔄 [叶片设计] 开始扩散采样")
        print(f"{'='*70}")
        print(f"  • 批量大小: {shape[0]}")
        print(f"  • 时间步数: {timesteps}")
        print(f"  • 设备: {device}")
        print(
            f"  • 目标性能（原始）: 流量={flow_rate:.2f} kg/s, 效率={efficiency:.2f}, 压比={pressure_ratio:.2f}"
        )
        print(
            f"  • 目标性能（归一化）: 流量={condition[0][0]:.2f}, 效率={condition[0][1]:.2f}, 压比={condition[0][2]:.2f}"
        )

        x_t = torch.randn(shape).to(device)
        performance = torch.tensor(condition, dtype=torch.float32).to(device)

        print(f"\n🧠 使用先验模型预测初始分布...")
        _report_progress(
            "sampling", 30, "使用先验模型预测初始分布...", context=context, reporter=reporter
        )
        prior = model1(performance).repeat(shape[0], 1).unsqueeze(2)
        print(f"✅ 先验预测完成")

        print(f"\n⏳ 开始扩散去噪过程 (共{timesteps}步)...")
        print(f"{'─'*70}")
        _report_progress(
            "sampling",
            35,
            f"开始扩散去噪 (共{timesteps}步)",
            context=context,
            reporter=reporter,
        )

        # 设置进度报告间隔
        report_interval = max(1, timesteps // 20)  # 每5%报告一次

        for i, t in enumerate(range(timesteps - 1, -1, -1)):
            if context is not None:
                context.check_cancelled()
            x = torch.cat((x_t, prior), dim=1)
            t_tensor = torch.full((shape[0],), t, dtype=torch.long).to(device)
            y_tensor = performance.repeat(shape[0], 1)
            with torch.no_grad():
                epsilon_pred = model(x, t_tensor, y_tensor)
            sqrt_one_minus_alpha_cumprod_t = torch.sqrt(1 - alphas_cumprod[t])
            x_t = (x_t - (betas[t] / sqrt_one_minus_alpha_cumprod_t) * epsilon_pred) / torch.sqrt(
                alphas[t]
            )
            if t > 0:
                x_t += torch.sqrt(betas[t]) * torch.randn_like(x_t)

            current_step = i + 1
            progress = current_step / timesteps * 100

            # 显示进度（终端和前端）
            if current_step % report_interval == 0 or i == 0 or i == timesteps - 1:
                bar_length = 40
                filled = int(bar_length * current_step / timesteps)
                bar = "█" * filled + "░" * (bar_length - filled)
                print(f"  [{bar}] {progress:.1f}% (步骤 {current_step}/{timesteps}, t={t})")

                # 报告到前端（35% + 50% * 扩散进度 = 35%-85%）
                frontend_progress = 35 + 50 * current_step / timesteps
                _report_progress(
                    "sampling",
                    frontend_progress,
                    f"扩散采样: {progress:.0f}% ({current_step}/{timesteps}步)",
                    context=context,
                    reporter=reporter,
                )

        print(f"{'─'*70}")
        print(f"✅ 扩散采样完成！")
        return x_t

    # 生成完整候选集合；生成模型不负责性能预测或 Top-k 筛选。
    gen_data = sample(
        generative_model,
        prior_model,
        target_norm,
        (batch_size, 21, 1),
        timesteps,
        alphas,
        alphas_cumprod,
        betas,
        device,
    )
    generated_normalized = gen_data.squeeze(-1).detach().cpu().numpy()
    finite_mask = np.isfinite(generated_normalized).all(axis=1)
    generated_normalized = generated_normalized[finite_mask]
    generated_normalized = np.clip(generated_normalized, 0.0, 1.0)
    generated_designs = generated_normalized * (design_max - design_min) + design_min
    lower_bounds = np.asarray([lower for lower, _ in BLADE_PARAMETER_BOUNDS], dtype=float)
    upper_bounds = np.asarray([upper for _, upper in BLADE_PARAMETER_BOUNDS], dtype=float)
    generated_designs = np.clip(generated_designs, lower_bounds, upper_bounds)
    generated_designs = generated_designs[np.isfinite(generated_designs).all(axis=1)]
    if generated_designs.shape[0] < top_k:
        raise RuntimeError(
            f"有效生成候选不足：需要 {top_k} 个，实际 {generated_designs.shape[0]} 个"
        )

    print(f"\n🎯 [候选排序] 批量预测并选择 Top-{top_k}...")
    print(f"  • 有效候选设计数: {generated_designs.shape[0]}")
    _report_progress(
        "evaluation", 87, "批量预测并排序生成候选...", context=context, reporter=reporter
    )
    predictions = predict_performance_batch_raw(
        generated_designs.tolist(),
        verbose=False,
        context=context,
        model_loader=evaluation_session.model_loader,
        model_dir=evaluation_session.model_dir,
        cache=evaluation_session.cache,
        cache_lock=evaluation_session.cache_lock,
        device=evaluation_session.device,
        checkpoint_path=predictor_model_path,
        geometry_path=design_paras_path,
        label_path=performance_paras_path,
    )
    topk_designs, pred, ranking = rank_generated_candidates(
        generated_designs,
        predictions,
        target_flow=flow_rate,
        target_pressure_ratio=pressure_ratio,
        top_k=top_k,
    )
    print(f"✅ 候选排序完成")
    _report_progress("evaluation", 92, "候选排序完成", context=context, reporter=reporter)
    print(f"\n📊 Top-{top_k}设计的预测性能:")
    for index, (performance, rank_info) in enumerate(zip(pred, ranking, strict=True), start=1):
        print(
            f"  设计 #{index}: 流量={performance[0]:.2f} kg/s, "
            f"效率={performance[1]:.4f}, 压比={performance[2]:.4f}, "
            f"排序分数={float(rank_info['score']):.6f}"
        )

    # 时间戳仅保留为兼容元数据；设计身份必须由调用方确定并贯穿整条运行链。
    import datetime

    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    task_id = validate_task_id(design_task_id) if design_task_id is not None else None

    # ==================== 只使用版本化CSV存储 ====================
    # 每个方案独立文件，支持版本管理
    versioned_csv_dir = None
    scheme_csv_paths = {}  # 记录每个方案的CSV路径

    if save_path:
        if task_id is None:
            raise ValueError("save_path=True requires design_task_id from the caller")
        if artifact_writer is None:
            raise RuntimeError("save_path=True requires a geometry artifact writer")

        for scheme_idx in range(1, top_k + 1):
            scheme_csv_path = artifact_writer(
                task_id,
                scheme_idx,
                1,
                topk_designs[scheme_idx - 1].tolist(),
            )
            scheme_csv_paths[scheme_idx] = scheme_csv_path
        versioned_csv_dir = os.path.dirname(next(iter(scheme_csv_paths.values())))
        print(f"  📁 版本化CSV目录: {task_id}/")
        print(f"  📁 生成 {top_k} 个方案CSV文件 (v1)")

    var_names = [
        "root_Angle_in（叶根进口金属角[°]）",
        "root_Angle_out（叶根出口金属角[°]）",
        "root_Chord（叶根弦长[m]）",
        "root_THmax_CH（叶根最大相对厚度[%]）",
        "root_THmaxP（叶根最大相对厚度位置[-]）",
        "root_SWA（叶根掠[m]）",
        "root_BOWA（叶根弯[m]）",
        "mid_Angle_in（叶中进口金属角[°]）",
        "mid_Angle_out（叶中出口金属角[°]）",
        "mid_Chord（叶中弦长[m]）",
        "mid_THmax_CH（叶中最大相对厚度[%]）",
        "mid_THmaxP（叶中最大相对厚度位置[-]）",
        "mid_SWA（叶中掠[m]）",
        "mid_BOWA（叶中弯[m]）",
        "tip_Angle_in（叶顶进口金属角[°]）",
        "tip_Angle_out（叶顶出口金属角[°]）",
        "tip_Chord（叶顶弦长[m]）",
        "tip_THmax_CH（叶顶最大相对厚度[%]）",
        "tip_THmaxP（叶顶最大相对厚度位置[-]）",
        "tip_SWA（叶顶掠[m]）",
        "tip_BOWA（叶顶弯[m]）",
        "mass flow rate（预测流量[kg/s]）",
        "isentropic efficiency（预测等熵效率[-]）",
        "total pressure ratio（预测总压比[-]）",
    ]
    # df = pd.DataFrame(topk_designs, columns=var_names)
    df = np.hstack((topk_designs, pred))

    print(f"\n📄 整理输出结果...")
    _report_progress("finalizing", 95, "整理输出结果...", context=context, reporter=reporter)

    # 创建结果字典
    result_dict = {}
    for i in range(df.shape[0]):
        design_dict = {}
        for j, var_name in enumerate(var_names):
            # 转换为 Python 原生 float 并保留 3 位小数（避免 JSON 序列化错误）
            design_dict[var_name] = round(float(df[i, j]), 3)
        result_dict[f"第{i+1}个设计结果"] = design_dict
    # ==================== 保存版本化CSV路径信息 ====================
    # csv_path 现在指向版本化目录（用于其他智能体查找）
    result_dict["csv_dir"] = versioned_csv_dir  # 版本化CSV目录
    result_dict["csv_path"] = scheme_csv_paths.get(1, "")  # 第一个方案的CSV路径（兼容性）
    result_dict["scheme_csv_paths"] = scheme_csv_paths  # 所有方案的CSV路径
    result_dict["csv_timestamp"] = timestamp
    result_dict["task_id"] = task_id  # 设计任务ID，用于版本管理
    result_dict["scheme_count"] = top_k  # 方案数量

    print(f"\n{'='*70}")
    print(f"✅ [叶片设计任务] 完成！")
    print(f"{'='*70}")
    print(f"📊 结果摘要:")
    print(f"  • 成功生成 {top_k} 个优化设计方案")
    print(f"  • 每个方案包含21维几何参数")
    print(f"  • 预测性能已验证")
    if save_path:
        print(f"  • 任务ID: {task_id}")
        print(f"  • CSV目录: {versioned_csv_dir}")
    print(f"{'='*70}\n")

    _report_progress("design_complete", 100, "叶片设计完成！", context=context, reporter=reporter)

    return result_dict
