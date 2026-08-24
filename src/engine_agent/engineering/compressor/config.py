"""从平台设置形成不可变的压气机组件配置视图。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from engine_agent.platform.settings import Settings


@dataclass(frozen=True, slots=True)
class CompressorConfig:
    """只暴露压气机功能实际消费的配置。"""

    settings: Settings
    project_root: Path
    model_dir: Path
    geometry_asset_dir: Path
    cfx_seed_dir: Path
    structural_asset_dir: Path
    command_timeout_seconds: float
    cfx_solve_timeout_seconds: float
    cfx_stop_confirm_timeout_seconds: float
    cfx_pre_executable: str | None
    cfx_solve_executable: str | None
    cfx_post_executable: str | None
    cfx_stop_executable: str | None
    numeca_executable: str | None
    openai_api_key: str | None
    openai_base_url: str | None
    openai_model_name: str | None

    @classmethod
    def from_settings(cls, settings: Settings) -> "CompressorConfig":
        return cls(
            settings=settings,
            project_root=settings.project_root,
            model_dir=settings.model_dir,
            geometry_asset_dir=settings.geometry_asset_dir,
            cfx_seed_dir=settings.cfx_seed_dir,
            structural_asset_dir=settings.structural_asset_dir,
            command_timeout_seconds=settings.command_timeout_seconds,
            cfx_solve_timeout_seconds=settings.cfx_solve_timeout_seconds,
            cfx_stop_confirm_timeout_seconds=settings.cfx_stop_confirm_timeout_seconds,
            cfx_pre_executable=settings.cfx_pre_executable,
            cfx_solve_executable=settings.cfx_solve_executable,
            cfx_post_executable=settings.cfx_post_executable,
            cfx_stop_executable=settings.cfx_stop_executable,
            numeca_executable=settings.numeca_executable,
            openai_api_key=settings.openai_api_key,
            openai_base_url=settings.openai_base_url,
            openai_model_name=settings.openai_model_name,
        )

    def environment_value(self, name: str, default: str | None = None) -> str | None:
        return self.settings.environment_value(name, default)


__all__ = ["CompressorConfig"]
