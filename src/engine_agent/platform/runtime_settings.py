"""主界面工程参数的白名单投影、校验和 .env 持久化。"""

from __future__ import annotations

import io
import math
import os
from pathlib import Path
import re
import tempfile

from dotenv.parser import parse_stream

from engine_agent.platform.settings import Settings

EDITABLE_FIELDS = {
    "overall_design_candidate_count": int,
    "overall_design_batch_size": int,
    "overall_design_sampling_steps": int,
    "turbine_design_candidate_count": int,
    "turbine_design_batch_size": int,
    "turbine_design_sampling_steps": int,
    "fluent_solve_cores": int,
    "fluent_iterations": int,
    "fluent_solve_timeout_seconds": float,
    "cfx_solve_partitions": int,
    "cfx_min_iterations": int,
    "cfx_max_iterations": int,
    "design_top_k": int,
    "design_batch_size": int,
    "design_timesteps": int,
}
READ_ONLY_FIELDS = (
    "fluent_probe_timeout_seconds",
    "context_window_tokens",
    "cfx_solve_timeout_seconds",
    "cfx_convergence_rms_limit",
    "cfx_convergence_max_limit",
    "cfx_convergence_gate",
    "cfd_dry_run",
    "demo_performance_projection",
)


def runtime_settings_payload(settings: Settings) -> dict:
    return {
        "values": {name: getattr(settings, name) for name in EDITABLE_FIELDS},
        "read_only": {name: getattr(settings, name) for name in READ_ONLY_FIELDS},
    }


def _render_env(content: str, updates: dict[str, str]) -> str:
    """只替换目标键的值，保留其注释及文件中其他内容。"""
    pending = dict(updates)
    parts = []
    newline = "\r\n" if "\r\n" in content else "\n"
    for binding in parse_stream(io.StringIO(content)):
        original = binding.original.string
        key = binding.key
        if key in updates:
            pattern = (
                rf"(?P<prefix>\s*(?:export[ \t]+)?{re.escape(key)}[ \t]*=[ \t]*)"
                r"(?:'(?:\\.|[^'])*'|\"(?:\\.|[^\"])*\"|[^\r\n]*?)"
                r"(?P<suffix>[ \t]*(?:#[^\r\n]*)?(?:\r?\n)?\Z)"
            )
            match = re.fullmatch(pattern, original)
            if match is None or binding.error:
                raise ValueError(f"无法更新 .env 配置项 {key}，请检查该行格式")
            value = updates[key].replace("\\", "\\\\").replace("'", "\\'")
            original = f"{match['prefix']}'{value}'{match['suffix']}"
            pending.pop(key, None)
        parts.append(original)
    rendered = "".join(parts)
    if pending and rendered and not rendered.endswith(("\n", "\r")):
        rendered += newline
    for key, value in pending.items():
        value = value.replace("\\", "\\\\").replace("'", "\\'")
        rendered += f"{key}='{value}'{newline}"
    return rendered


def save_runtime_settings(settings: Settings, values: object) -> Settings:
    if not isinstance(values, dict) or not values:
        raise ValueError("values 必须包含至少一个需要修改的配置项")
    if values.keys() - EDITABLE_FIELDS.keys():
        raise ValueError("包含未知或只读配置项")
    updates = {}
    for name, value in values.items():
        expected = EDITABLE_FIELDS[name]
        valid = (
            type(value) in (int, float) and math.isfinite(value)
            if expected is float
            else type(value) is expected
        )
        if not valid or (isinstance(value, str) and not value.strip()):
            raise ValueError(f"配置项 {name} 的类型或数值无效")
        updates[f"ENGINE_AGENT_{name.upper()}"] = str(value).strip()
    candidate = Settings.from_env(
        {**settings.environment, **settings.canonical_environment(), **updates},
        project_root=settings.project_root,
        warn_legacy=False,
    )
    if candidate.cfx_min_iterations > candidate.cfx_max_iterations:
        raise ValueError("最小迭代次数不能大于最大迭代次数")

    destination = settings.project_root / ".env"
    update_env_file(destination, updates)
    return candidate


def update_env_file(destination: Path, updates: dict[str, str]) -> None:
    """Web 和工程进程对同一 .env 的读、合并、替换持有同一文件锁。"""
    from filelock import FileLock

    with FileLock(str(destination) + ".lock", timeout=10):
        try:
            with destination.open(encoding="utf-8", newline="") as handle:
                content = handle.read()
        except FileNotFoundError:
            content = ""
        rendered = _render_env(content, updates)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                newline="",
                dir=destination.parent,
                prefix=".env.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temporary = Path(handle.name)
                handle.write(rendered)
            os.replace(temporary, destination)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
