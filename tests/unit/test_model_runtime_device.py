from __future__ import annotations

from types import SimpleNamespace
import threading

import numpy as np
import pytest
import torch

from engine_agent.engineering.compressor.contracts import BLADE_PARAMETER_BOUNDS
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
    with pytest.raises(ValueError, match="cpu、cuda 或 mps"):
        evaluation_service.resolve_device("cuda:0")


def test_raw_evaluation_reports_missing_runtime_cache_contract() -> None:
    runtime = SimpleNamespace(
        model_loader=object(),
        config=SimpleNamespace(model_dir="models"),
    )

    with pytest.raises(RuntimeError, match="evaluation_cache, evaluation_lock"):
        evaluation_service.predict_performance_batch_raw(
            [np.zeros(21).tolist()],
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
        calls.append(kwargs)
        return np.tile(np.asarray([[15.0, 0.9, 1.5]]), (len(designs), 1))

    monkeypatch.setattr(optimization_service, "predict_performance_batch_raw", fake_predict)
    runtime = SimpleNamespace(
        model_loader=object(),
        config=SimpleNamespace(model_dir="models"),
    )
    if shared_runtime_cache:
        runtime.evaluation_cache = {}
        runtime.evaluation_lock = threading.RLock()

    evaluate = optimization_service._raw_unit_batch_adapter(runtime, None)
    assert len(evaluate([np.zeros(21)])) == 1
    assert len(evaluate([np.ones(21)])) == 1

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


class _DesignLoader:
    def signature(self, paths):
        return tuple((str(path), 0) for path in paths)

    def load_numpy(self, path):
        if "label" in str(path):
            return np.asarray([[10.0, 0.7, 1.2], [20.0, 1.0, 2.0]])
        bounds = np.asarray(BLADE_PARAMETER_BOUNDS, dtype=float)
        return np.vstack((bounds[:, 0], bounds[:, 1]))

    def load_torch(self, path, *, map_location):
        del path, map_location
        return {}


class _DummyDiffusionModel:
    def __init__(self, *args, **kwargs):
        del args, kwargs

    def to(self, device):
        del device
        return self

    def load_state_dict(self, state):
        del state

    def eval(self):
        return self

    def __call__(self, values, timestep, condition):
        del timestep, condition
        return torch.zeros_like(values[:, :21])


class _DummyPriorModel(_DummyDiffusionModel):
    def __call__(self, condition):
        return torch.zeros((condition.shape[0], 21), device=condition.device)


def test_design_uses_call_local_cache_for_simplified_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(evaluation_service, "get_device", lambda: "cpu")

    def fake_predict(designs, **kwargs):
        calls.append(kwargs)
        return np.tile(np.asarray([[15.0, 0.9, 1.5]]), (len(designs), 1))

    monkeypatch.setattr(design_service, "UNet1D", _DummyDiffusionModel)
    monkeypatch.setattr(design_service, "Prior_UNet", _DummyPriorModel)
    monkeypatch.setattr(design_service, "predict_performance_batch_raw", fake_predict)
    runtime = SimpleNamespace(
        model_loader=_DesignLoader(),
        config=SimpleNamespace(model_dir="models"),
        geometry_artifact_writer=None,
    )

    result = design_service.blade_design(
        15.0,
        0.9,
        1.5,
        save_path=False,
        batch_size=2,
        timesteps=1,
        top_k=1,
        runtime=runtime,
    )

    assert result["scheme_count"] == 1
    assert len(calls) == 1
    assert isinstance(calls[0]["cache"], dict)
    assert calls[0]["cache_lock"] is not None
    assert calls[0]["device"] == "cpu"
    assert not hasattr(runtime, "evaluation_cache")
