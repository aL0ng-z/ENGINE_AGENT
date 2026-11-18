from pathlib import Path
import warnings

import pytest

from engine_agent.platform.settings import (
    LegacyEnvironmentVariableWarning,
    Settings,
    SettingsError,
    resolve_environment_value,
)
from engine_agent.platform.paths import RuntimePaths
from engine_agent.engineering.compressor.config import CompressorConfig
from engine_agent.engineering.compressor.paths import CompressorPaths


def test_canonical_environment_variable_has_priority_and_warns_about_legacy():
    environment = {
        "OPENAI_API_KEY": "canonical",
        "API_KEY": "legacy",
    }

    with warnings.catch_warnings(record=True) as captured:
        warnings.simplefilter("always")
        value = resolve_environment_value(
            "OPENAI_API_KEY",
            ("API_KEY",),
            environ=environment,
        )

    assert value == "canonical"
    assert len(captured) == 1
    assert issubclass(captured[0].category, LegacyEnvironmentVariableWarning)
    assert "ignored" in str(captured[0].message)


def test_legacy_environment_variable_is_supported_with_warning():
    with pytest.warns(LegacyEnvironmentVariableWarning, match="deprecated"):
        value = resolve_environment_value(
            "OPENAI_BASE_URL",
            ("BASE_URL",),
            environ={"BASE_URL": "https://legacy.example/v1"},
        )

    assert value == "https://legacy.example/v1"


def test_cfx_mondata_setting_supports_canonical_and_legacy_alias(tmp_path):
    canonical = Settings.from_env(
        {
            "ENGINE_AGENT_CFX_MONDATA_EXE": "C:/ANSYS/cfx5mondata.exe",
            "CFX_MONDATA_EXE": "D:/legacy/cfx5mondata.exe",
        },
        project_root=tmp_path,
        warn_legacy=False,
    )
    legacy = Settings.from_env(
        {"CFX_MONDATA_EXE": "D:/legacy/cfx5mondata.exe"},
        project_root=tmp_path,
        warn_legacy=False,
    )

    assert canonical.cfx_mondata_executable == "C:/ANSYS/cfx5mondata.exe"
    assert (
        canonical.canonical_environment()["ENGINE_AGENT_CFX_MONDATA_EXE"]
        == "C:/ANSYS/cfx5mondata.exe"
    )
    assert legacy.cfx_mondata_executable == "D:/legacy/cfx5mondata.exe"


def test_settings_resolve_relative_runtime_and_asset_paths_from_project(tmp_path):
    settings = Settings.from_env(
        {
            "ENGINE_AGENT_DATA_DIR": "runtime-data",
            "ENGINE_AGENT_ASSET_DIR": "asset-data",
            "ENGINE_AGENT_MODEL_DIR": "models",
            "ENGINE_AGENT_GEOMETRY_ASSET_DIR": "geometry-assets",
            "ENGINE_AGENT_CFX_SEED_DIR": "cfx-assets",
            "ENGINE_AGENT_STRUCTURAL_ASSET_DIR": "structural-assets",
        },
        project_root=tmp_path,
    )

    assert settings.project_root == tmp_path.resolve()
    assert settings.data_dir == (tmp_path / "runtime-data").resolve()
    assert settings.asset_dir == (tmp_path / "asset-data").resolve()
    assert settings.overall_model_path == (
        tmp_path / "asset-data" / "performance" / "models" / "fm_cfg_local_5condition.pth"
    ).resolve()
    assert settings.model_dir == (tmp_path / "models").resolve()
    assert settings.geometry_asset_dir == (tmp_path / "geometry-assets").resolve()
    assert settings.cfx_seed_dir == (tmp_path / "cfx-assets").resolve()
    assert settings.structural_asset_dir == (tmp_path / "structural-assets").resolve()
    assert settings.web_host == "127.0.0.1"
    assert settings.web_port == 5002
    assert settings.viewer_port == 9000


def test_settings_use_project_local_0_2_layout_by_default(tmp_path):
    settings = Settings.from_env({}, project_root=tmp_path)
    assert settings.data_dir == (tmp_path / "var" / "runtime").resolve()
    assert settings.asset_dir == (tmp_path / "var" / "assets").resolve()
    assert settings.overall_model_path == (
        tmp_path
        / "var"
        / "assets"
        / "performance"
        / "models"
        / "fm_cfg_local_5condition.pth"
    ).resolve()
    assert settings.model_dir == (tmp_path / "var" / "assets" / "compressor" / "models").resolve()
    assert (
        settings.geometry_asset_dir
        == (tmp_path / "var" / "assets" / "compressor" / "geometry").resolve()
    )
    assert settings.cfx_seed_dir == (tmp_path / "var" / "assets" / "compressor" / "cfx").resolve()
    assert (
        settings.structural_asset_dir
        == (tmp_path / "var" / "assets" / "compressor" / "structural").resolve()
    )
    assert settings.migration_dir == (tmp_path / "var" / "migration").resolve()
    assert settings.releases_dir == (tmp_path / "var" / "releases").resolve()
    assert settings.allow_legacy_paths is False
    assert settings.design_top_k == 1
    assert settings.design_batch_size == 50
    assert settings.design_timesteps == 100
    assert settings.cfd_max_concurrency == 2
    assert settings.cfx_solve_partitions == 20
    assert settings.cfx_min_iterations == 30
    assert settings.cfx_max_iterations == 30
    assert settings.cfx_turbulence_model == "k epsilon"
    assert settings.cfd_monitor_refresh_interval_ms == 2000
    assert settings.cfd_monitor_idle_ttl_seconds == 1800
    assert settings.cfd_monitor_log_tail_chars == 120000
    assert settings.cfx_convergence_rms_limit == 1e-2
    assert settings.cfx_convergence_max_limit == 1.0
    assert settings.cfx_convergence_gate is False
    assert settings.demo_performance_projection is False
    assert settings.structural_max_concurrency == 2


def test_generative_design_defaults_can_be_configured_from_environment(tmp_path):
    settings = Settings.from_env(
        {
            "ENGINE_AGENT_DESIGN_TOP_K": "5",
            "ENGINE_AGENT_DESIGN_BATCH_SIZE": "80",
            "ENGINE_AGENT_DESIGN_TIMESTEPS": "120",
        },
        project_root=tmp_path,
    )

    assert settings.design_top_k == 5
    assert settings.design_batch_size == 80
    assert settings.design_timesteps == 120
    assert settings.canonical_environment()["ENGINE_AGENT_DESIGN_TOP_K"] == "5"
    assert settings.canonical_environment()["ENGINE_AGENT_DESIGN_BATCH_SIZE"] == "80"
    assert settings.canonical_environment()["ENGINE_AGENT_DESIGN_TIMESTEPS"] == "120"


def test_overall_model_path_can_be_configured_and_exported(tmp_path):
    settings = Settings.from_env(
        {"ENGINE_AGENT_OVERALL_MODEL_PATH": "models/overall-five-condition.pth"},
        project_root=tmp_path,
    )

    expected = (tmp_path / "models" / "overall-five-condition.pth").resolve()
    assert settings.overall_model_path == expected
    assert settings.canonical_environment()["ENGINE_AGENT_OVERALL_MODEL_PATH"] == str(
        expected
    )


def test_simulation_concurrency_can_be_configured_and_exported(tmp_path):
    settings = Settings.from_env(
        {
            "ENGINE_AGENT_CFD_MAX_CONCURRENCY": "3",
            "ENGINE_AGENT_CFX_SOLVE_PARTITIONS": "16",
            "ENGINE_AGENT_STRUCTURAL_MAX_CONCURRENCY": "4",
        },
        project_root=tmp_path,
    )

    assert settings.cfd_max_concurrency == 3
    assert settings.cfx_solve_partitions == 16
    assert settings.structural_max_concurrency == 4
    assert settings.canonical_environment()["ENGINE_AGENT_CFD_MAX_CONCURRENCY"] == "3"
    assert settings.canonical_environment()["ENGINE_AGENT_CFX_SOLVE_PARTITIONS"] == "16"
    assert settings.canonical_environment()["ENGINE_AGENT_STRUCTURAL_MAX_CONCURRENCY"] == "4"


def test_cfx_physics_solver_settings_are_typed_and_exported(tmp_path):
    settings = Settings.from_env(
        {
            "ENGINE_AGENT_CFX_MAX_ITERATIONS": "640",
            "ENGINE_AGENT_CFX_TURBULENCE_MODEL": "k epsilon",
        },
        project_root=tmp_path,
    )

    assert settings.cfx_max_iterations == 640
    assert settings.cfx_turbulence_model == "k epsilon"
    canonical = settings.canonical_environment()
    assert canonical["ENGINE_AGENT_CFX_MAX_ITERATIONS"] == "640"
    assert canonical["ENGINE_AGENT_CFX_TURBULENCE_MODEL"] == "k epsilon"


def test_cfx_monitor_and_convergence_settings_are_typed_and_exported(tmp_path):
    settings = Settings.from_env(
        {
            "ENGINE_AGENT_CFD_MONITOR_REFRESH_INTERVAL_MS": "1500",
            "ENGINE_AGENT_CFD_MONITOR_IDLE_TTL_SECONDS": "60",
            "ENGINE_AGENT_CFD_MONITOR_LOG_TAIL_CHARS": "8000",
            "ENGINE_AGENT_CFX_CONVERGENCE_RMS_LIMIT": "5e-5",
            "ENGINE_AGENT_CFX_CONVERGENCE_MAX_LIMIT": "2e-3",
            "ENGINE_AGENT_CFX_CONVERGENCE_GATE": "true",
            "ENGINE_AGENT_DEMO_PERFORMANCE_PROJECTION": "true",
        },
        project_root=tmp_path,
    )

    assert settings.cfd_monitor_refresh_interval_ms == 1500
    assert settings.cfd_monitor_idle_ttl_seconds == 60
    assert settings.cfd_monitor_log_tail_chars == 8000
    assert settings.cfx_convergence_rms_limit == 5e-5
    assert settings.cfx_convergence_max_limit == 2e-3
    assert settings.cfx_convergence_gate is True
    assert settings.demo_performance_projection is True
    canonical = settings.canonical_environment()
    assert canonical["ENGINE_AGENT_CFD_MONITOR_REFRESH_INTERVAL_MS"] == "1500"
    assert canonical["ENGINE_AGENT_CFX_CONVERGENCE_GATE"] == "true"
    assert canonical["ENGINE_AGENT_DEMO_PERFORMANCE_PROJECTION"] == "true"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("ENGINE_AGENT_PORT", "not-an-int"),
        ("ENGINE_AGENT_PORT", "70000"),
        ("ENGINE_AGENT_DEBUG", "sometimes"),
        ("ENGINE_AGENT_COMMAND_TIMEOUT_SECONDS", "0"),
        ("ENGINE_AGENT_CFX_SOLVE_TIMEOUT_SECONDS", "not-a-number"),
        ("ENGINE_AGENT_CFX_SOLVE_TIMEOUT_SECONDS", "-1"),
        ("ENGINE_AGENT_CFX_STOP_CONFIRM_TIMEOUT_SECONDS", "0"),
        ("ENGINE_AGENT_CFX_STOP_CONFIRM_TIMEOUT_SECONDS", "0.5"),
        ("ENGINE_AGENT_CFX_STOP_CONFIRM_TIMEOUT_SECONDS", "nan"),
        ("ENGINE_AGENT_CFX_STOP_CONFIRM_TIMEOUT_SECONDS", "inf"),
        ("ENGINE_AGENT_DESIGN_TOP_K", "0"),
        ("ENGINE_AGENT_DESIGN_BATCH_SIZE", "501"),
        ("ENGINE_AGENT_DESIGN_TIMESTEPS", "not-an-int"),
        ("ENGINE_AGENT_CFD_MAX_CONCURRENCY", "0"),
        ("ENGINE_AGENT_CFD_MAX_CONCURRENCY", "-1"),
        ("ENGINE_AGENT_CFD_MAX_CONCURRENCY", "not-an-int"),
        ("ENGINE_AGENT_CFD_MAX_CONCURRENCY", "21"),
        ("ENGINE_AGENT_CFX_SOLVE_PARTITIONS", "0"),
        ("ENGINE_AGENT_CFX_SOLVE_PARTITIONS", "not-an-int"),
        ("ENGINE_AGENT_CFX_SOLVE_PARTITIONS", "257"),
        ("ENGINE_AGENT_CFX_MAX_ITERATIONS", "0"),
        ("ENGINE_AGENT_CFX_MAX_ITERATIONS", "not-an-int"),
        ("ENGINE_AGENT_CFX_MAX_ITERATIONS", "1000001"),
        ("ENGINE_AGENT_CFX_TURBULENCE_MODEL", "SST\nSOLVER CONTROL"),
        ("ENGINE_AGENT_CFX_TURBULENCE_MODEL", "SST#comment"),
        ("ENGINE_AGENT_CFD_MONITOR_REFRESH_INTERVAL_MS", "249"),
        ("ENGINE_AGENT_CFD_MONITOR_IDLE_TTL_SECONDS", "0"),
        ("ENGINE_AGENT_CFD_MONITOR_LOG_TAIL_CHARS", "-1"),
        ("ENGINE_AGENT_CFX_CONVERGENCE_RMS_LIMIT", "nan"),
        ("ENGINE_AGENT_CFX_CONVERGENCE_RMS_LIMIT", "0"),
        ("ENGINE_AGENT_CFX_CONVERGENCE_MAX_LIMIT", "inf"),
        ("ENGINE_AGENT_CFX_CONVERGENCE_GATE", "maybe"),
        ("ENGINE_AGENT_DEMO_PERFORMANCE_PROJECTION", "maybe"),
        ("ENGINE_AGENT_STRUCTURAL_MAX_CONCURRENCY", "0"),
        ("ENGINE_AGENT_STRUCTURAL_MAX_CONCURRENCY", "-1"),
        ("ENGINE_AGENT_STRUCTURAL_MAX_CONCURRENCY", "not-an-int"),
        ("ENGINE_AGENT_STRUCTURAL_MAX_CONCURRENCY", "21"),
    ],
)
def test_settings_reject_invalid_values(tmp_path, name, value):
    with pytest.raises(SettingsError, match=name):
        Settings.from_env({name: value}, project_root=tmp_path)


def test_cfx_solve_timeout_defaults_overrides_and_allows_unlimited(tmp_path):
    default = Settings.from_env({}, project_root=tmp_path)
    assert default.command_timeout_seconds == 300.0
    assert default.cfx_solve_timeout_seconds == 14400.0

    configured = Settings.from_env(
        {"ENGINE_AGENT_CFX_SOLVE_TIMEOUT_SECONDS": "7200"},
        project_root=tmp_path,
    )
    assert configured.cfx_solve_timeout_seconds == 7200.0
    assert configured.canonical_environment()["ENGINE_AGENT_CFX_SOLVE_TIMEOUT_SECONDS"] == "7200.0"

    # 0 关闭求解超时（使用点转换为 None），而全局命令超时不接受 0。
    unlimited = Settings.from_env(
        {"ENGINE_AGENT_CFX_SOLVE_TIMEOUT_SECONDS": "0"},
        project_root=tmp_path,
    )
    assert unlimited.cfx_solve_timeout_seconds == 0.0
    assert (unlimited.cfx_solve_timeout_seconds or None) is None


def test_cfx_stop_confirmation_timeout_defaults_overrides_and_exports(tmp_path):
    default = Settings.from_env({}, project_root=tmp_path)
    assert default.cfx_stop_confirm_timeout_seconds == 60.0

    configured = Settings.from_env(
        {"ENGINE_AGENT_CFX_STOP_CONFIRM_TIMEOUT_SECONDS": "75.5"},
        project_root=tmp_path,
    )
    assert configured.cfx_stop_confirm_timeout_seconds == 75.5
    assert (
        configured.canonical_environment()[
            "ENGINE_AGENT_CFX_STOP_CONFIRM_TIMEOUT_SECONDS"
        ]
        == "75.5"
    )
    assert (
        CompressorConfig.from_settings(configured).cfx_stop_confirm_timeout_seconds
        == 75.5
    )


def test_env_example_declares_cfx_stop_confirmation_timeout():
    env_example = Path(__file__).parents[2] / ".env.example"
    text = env_example.read_text(encoding="utf-8")

    assert "ENGINE_AGENT_CFX_STOP_CONFIRM_TIMEOUT_SECONDS=60" in text


def test_env_example_asset_root_relocates_default_assets(tmp_path):
    from dotenv import dotenv_values

    sample = Path(__file__).parents[2] / ".env.example"
    environ = {**dotenv_values(sample), "ENGINE_AGENT_ASSET_DIR": "shared-assets"}
    settings = Settings.from_env(environ, project_root=tmp_path)
    for path in (
        settings.model_dir,
        settings.overall_model_path,
        settings.geometry_asset_dir,
        settings.cfx_seed_dir,
        settings.structural_asset_dir,
    ):
        assert path.is_relative_to(tmp_path / "shared-assets")


def test_export_canonical_environment_does_not_overwrite_by_default(tmp_path):
    settings = Settings.from_env(
        {"API_KEY": "legacy-key"},
        project_root=tmp_path,
        warn_legacy=False,
    )
    target = {"OPENAI_API_KEY": "existing-key"}

    settings.export_canonical_environment(target)

    assert target["OPENAI_API_KEY"] == "existing-key"
    assert target["ENGINE_AGENT_DATA_DIR"] == str((tmp_path / "var" / "runtime").resolve())
    assert target["ENGINE_AGENT_ASSET_DIR"] == str((tmp_path / "var" / "assets").resolve())


def test_absolute_data_dir_is_not_rebased(tmp_path):
    absolute_data_dir = (tmp_path / "elsewhere").resolve()
    settings = Settings.from_env(
        {"ENGINE_AGENT_DATA_DIR": str(absolute_data_dir)},
        project_root=tmp_path / "project",
    )
    assert settings.data_dir == absolute_data_dir


@pytest.mark.parametrize(
    "environment",
    [
        {"ENGINE_AGENT_ALLOW_LEGACY_PATHS": "true"},
        {
            "ENGINE_AGENT_ALLOW_LEGACY_PATHS": "true",
            "ENGINE_AGENT_DISABLE_LEGACY_FALLBACK": "false",
        },
        {
            "ENGINE_AGENT_ALLOW_LEGACY_PATHS": "not-a-boolean",
            "ENGINE_AGENT_DISABLE_LEGACY_FALLBACK": "not-a-boolean",
        },
    ],
)
def test_legacy_path_environment_switches_are_ignored(tmp_path, environment):
    settings = Settings.from_env(
        environment,
        project_root=tmp_path,
    )
    assert settings.allow_legacy_paths is False
    assert settings.environment_value("ENGINE_AGENT_ALLOW_LEGACY_PATHS") is None
    assert settings.environment_value("ENGINE_AGENT_DISABLE_LEGACY_FALLBACK") is None
    assert "ENGINE_AGENT_ALLOW_LEGACY_PATHS" not in settings.canonical_environment()
    assert "ENGINE_AGENT_DISABLE_LEGACY_FALLBACK" not in settings.canonical_environment()
    runtime_paths = RuntimePaths.from_settings(settings)
    compressor_paths = CompressorPaths.from_settings(settings)
    assert runtime_paths.allow_legacy is False
    assert compressor_paths.allow_legacy is False
    assert compressor_paths.cfd.ALLOW_LEGACY is False
    assert compressor_paths.versioned.ALLOW_LEGACY is False


def test_settings_repr_never_exposes_api_key(tmp_path):
    settings = Settings.from_env(
        {"OPENAI_API_KEY": "super-secret-value"},
        project_root=tmp_path,
    )
    assert "super-secret-value" not in repr(settings)
