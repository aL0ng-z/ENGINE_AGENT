from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pytest
import torch

from engine_agent.bootstrap import create_application_container
from engine_agent.engineering.compressor.design import service as design_service
from engine_agent.engineering.compressor.evaluation import service as evaluation_service
from engine_agent.platform.settings import Settings

GOLDEN_PATH = Path(__file__).resolve().parents[1] / "golden" / "model_inference.json"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


@pytest.mark.external_model
def test_trusted_model_assets_and_cpu_inference_match_golden(monkeypatch):
    golden = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
    tolerance = float(golden["absolute_tolerance"])
    settings = Settings.from_env(warn_legacy=False)
    model_dir = settings.model_dir
    missing = [name for name in golden["assets"] if not (model_dir / name).is_file()]
    if missing:
        pytest.skip(f"trusted local model assets are unavailable: {missing}")

    assert {name: _sha256(model_dir / name) for name in sorted(golden["assets"])} == dict(
        sorted(golden["assets"].items())
    )

    container = create_application_container(settings)
    runtime = container.component_runtime("compressor")
    context = container.execution_context(
        session_id="external-model-golden",
        task_id="task_20260720_150000_model_golden",
    )
    with runtime.bind(context):
        monkeypatch.setattr(evaluation_service, "get_device", lambda: "cpu")
        evaluation_service.clear_model_cache(runtime)
        result = evaluation_service.blade_performance_evaluation(
            [golden["evaluation"]["input"]],
            verbose=False,
            runtime=runtime,
            context=context,
        )

        assert result["status"] == "success"
        assert result["parameter_contract"] == "centrifugal-22d-v1"
        assert result["performance_fields"] == ["IsEff2", "MassOut", "PressRatio"]
        assert len(result["predictions"]) == 1
        evaluated = result["predictions"][0]
        assert evaluated["params_22d"] == pytest.approx(
            golden["evaluation"]["input"], abs=tolerance, rel=0
        )
        assert evaluated["performance"] == pytest.approx(
            golden["evaluation"]["performance"], abs=tolerance, rel=0
        )

        design = golden["design"]
        np.random.seed(design["seed"])
        torch.manual_seed(design["seed"])
        torch.set_num_threads(1)
        generated = design_service.blade_design(
            **design["targets"],
            save_path=False,
            batch_size=design["batch_size"],
            timesteps=design["timesteps"],
            top_k=design["top_k"],
            device="cpu",
            random_seed=design["seed"],
            runtime=runtime,
            context=context,
        )
    assert generated["status"] == "success"
    assert generated["parameter_contract"] == "centrifugal-22d-v1"
    assert generated["performance_fields"] == ["IsEff2", "MassOut", "PressRatio"]
    assert generated["target_performance"] == pytest.approx(
        design["targets"], abs=tolerance, rel=0
    )
    assert generated["scheme_count"] == 1
    selected = generated["designs"][0]
    assert selected["params_22d"] == pytest.approx(
        design["params_22d"], abs=tolerance, rel=0
    )
    assert selected["predicted_performance"] == pytest.approx(
        design["predicted_performance"], abs=tolerance, rel=0
    )
    assert selected["feasible"] is design["feasible"]
    assert selected["IsEff2_target_met"] is design["IsEff2_target_met"]
    assert selected["MassOut_relative_error"] == pytest.approx(
        design["MassOut_relative_error"], abs=tolerance, rel=0
    )
    assert selected["PressRatio_relative_error"] == pytest.approx(
        design["PressRatio_relative_error"], abs=tolerance, rel=0
    )


@pytest.mark.external_model
def test_trusted_model_assets_use_cuda_in_auto_mode():
    if not torch.cuda.is_available():
        pytest.skip("CUDA is unavailable in the active engine-agent environment")

    golden = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
    settings = Settings.from_env(warn_legacy=False)
    model_dir = settings.model_dir
    missing = [name for name in golden["assets"] if not (model_dir / name).is_file()]
    if missing:
        pytest.skip(f"trusted local model assets are unavailable: {missing}")

    container = create_application_container(settings)
    runtime = container.component_runtime("compressor")
    context = container.execution_context(
        session_id="external-model-cuda",
        task_id="task_20260721_160000_model_cuda",
    )
    with runtime.bind(context):
        evaluation_service.clear_model_cache(runtime)
        try:
            prediction = evaluation_service.predict_performance_batch_raw(
                [golden["evaluation"]["input"]],
                verbose=False,
                runtime=runtime,
                context=context,
            )
            assert prediction.shape == (1, 3)
            assert np.isfinite(prediction).all()
            assert {key[0] for key in runtime.evaluation_cache} == {"cuda"}
            model = next(iter(runtime.evaluation_cache.values()))[0]
            assert next(model.parameters()).device.type == "cuda"
        finally:
            evaluation_service.clear_model_cache(runtime)
