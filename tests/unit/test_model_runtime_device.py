from __future__ import annotations

from types import SimpleNamespace
import threading

import numpy as np
import pytest

from engine_agent.engineering.compressor.contracts import BLADE_22D_BASELINE
from engine_agent.engineering.compressor.design import service as design_service
from engine_agent.engineering.compressor.evaluation import service as evaluation_service
from engine_agent.engineering.compressor.optimization import service as optimization_service


def test_auto_device_order_is_cuda_then_mps_then_cpu(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(evaluation_service.torch.cuda, "is_available", lambda: True)
    monkeypatch.setattr(evaluation_service, "_mps_is_available", lambda: True)
    assert evaluation_service.resolve_device() == "cuda"

    monkeypatch.setattr(evaluation_service.torch.cuda, "is_available", lambda: False)
    assert evaluation_service.resolve_device() == "mps"

    monkeypatch.setattr(evaluation_service, "_mps_is_available", lambda: False)
    assert evaluation_service.resolve_device() == "cpu"


def test_explicit_device_override_is_validated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(evaluation_service.torch.cuda, "is_available", lambda: True)
    assert evaluation_service.resolve_device(" CPU ") == "cpu"
    assert evaluation_service.resolve_device("cuda") == "cuda"

    monkeypatch.setattr(evaluation_service.torch.cuda, "is_available", lambda: False)
    with pytest.raises(RuntimeError, match="CUDA"):
        evaluation_service.resolve_device("cuda")
    with pytest.raises(ValueError, match="cpu, cuda or mps"):
        evaluation_service.resolve_device("cuda:0")


def test_raw_evaluation_reports_missing_runtime_cache_contract() -> None:
    runtime = SimpleNamespace(
        model_loader=object(),
        config=SimpleNamespace(model_dir="models"),
    )

    with pytest.raises(RuntimeError, match="evaluation_cache, evaluation_lock"):
        evaluation_service.predict_performance_batch_raw(
            [list(BLADE_22D_BASELINE)],
            verbose=False,
            runtime=runtime,
            device="cpu",
        )


@pytest.mark.parametrize("shared_runtime_cache", [False, True])
def test_optimization_adapter_reuses_one_cache_pair_across_batches(
    monkeypatch: pytest.MonkeyPatch,
    shared_runtime_cache: bool,
) -> None:
    monkeypatch.setattr(evaluation_service, "get_device", lambda: "cpu")
    calls: list[dict[str, object]] = []

    def fake_predict(designs, **kwargs):
        assert all(len(row) == 22 for row in designs)
        calls.append(kwargs)
        return np.tile(np.asarray([[0.8, 0.856, 4.675]]), (len(designs), 1))

    monkeypatch.setattr(optimization_service, "predict_performance_batch_raw", fake_predict)
    runtime = SimpleNamespace(
        model_loader=object(),
        config=SimpleNamespace(model_dir="models"),
    )
    if shared_runtime_cache:
        runtime.evaluation_cache = {}
        runtime.evaluation_lock = threading.RLock()

    evaluate = optimization_service._unit_batch_evaluator(runtime, None)
    assert len(evaluate([np.zeros(22)])) == 1
    assert len(evaluate([np.ones(22)])) == 1

    assert calls[0]["cache"] is calls[1]["cache"]
    assert calls[0]["cache_lock"] is calls[1]["cache_lock"]
    assert calls[0]["device"] == calls[1]["device"] == "cpu"
    if shared_runtime_cache:
        assert calls[0]["cache"] is runtime.evaluation_cache
        assert calls[0]["cache_lock"] is runtime.evaluation_lock
    else:
        assert isinstance(calls[0]["cache"], dict)
        assert calls[0]["cache"] is not None
        assert calls[0]["cache_lock"] is not None


def test_design_returns_native_22d_payload_with_shared_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []
    runtime = SimpleNamespace(
        model_loader=object(),
        config=SimpleNamespace(model_dir="models"),
        evaluation_cache={},
        evaluation_lock=threading.RLock(),
        geometry_artifact_writer=None,
    )

    monkeypatch.setattr(design_service, "resolve_device", lambda _device=None: "cpu")
    monkeypatch.setattr(
        design_service,
        "_load_generator",
        lambda *_args, **_kwargs: (object(), {}),
    )
    monkeypatch.setattr(
        design_service,
        "_generate_candidates",
        lambda *_args, n_samples, **_kwargs: np.tile(
            np.asarray(BLADE_22D_BASELINE, dtype=float), (n_samples, 1)
        ),
    )

    def fake_predict(designs, **kwargs):
        calls.append(kwargs)
        return np.tile(np.asarray([[0.8, 0.856, 4.675]]), (len(designs), 1))

    monkeypatch.setattr(design_service, "predict_performance_batch_raw", fake_predict)

    result = design_service.blade_design(
        0.8,
        0.856,
        4.675,
        save_path=False,
        batch_size=2,
        timesteps=1,
        top_k=1,
        runtime=runtime,
    )

    assert result["parameter_contract"] == "centrifugal-22d-v1"
    assert result["performance_fields"] == ["IsEff2", "MassOut", "PressRatio"]
    assert len(result["designs"][0]["params_22d"]) == 22
    assert len(calls) == 1
    assert calls[0]["runtime"] is runtime
    assert calls[0]["device"] == "cpu"
