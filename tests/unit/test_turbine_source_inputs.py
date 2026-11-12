"""已发布涡轮来源的候选选择与参数免抄合同。"""

import csv
import json

import pytest

from engine_agent.engineering.component_runtime import begin_component_run, publish_component_run
from engine_agent.engineering.turbine.design.parameter_space import load_parameter_space


def setup_source(container, kind="design", *, published=True):
    container.session_registry.save("owner")
    container.session_repository.begin_turn("owner", "source", status="running")
    context = container.execution_context(session_id="owner", execution_id="source")
    run = begin_component_run(context, component_id="turbine", kind=kind)
    space = load_parameter_space()
    params = [
        [lo + (hi - lo) * ratio for lo, hi in zip(space.lower, space.upper)] for ratio in (0.4, 0.6)
    ]
    target = {"mass_flow": 0.86, "expansion_ratio": 2.07, "efficiency": 0.87}
    if kind == "design":
        with (run.bundle_dir / "ranked_top_k.csv").open(
            "w", encoding="utf-8", newline=""
        ) as handle:
            writer = csv.DictWriter(handle, fieldnames=["rank", "candidate_id", *space.names])
            writer.writeheader()
            for rank, candidate, values in zip((1, 2), (19, 7), params):
                writer.writerow(
                    {"rank": rank, "candidate_id": candidate, **dict(zip(space.names, values))}
                )
        (run.bundle_dir / "target.json").write_text(json.dumps(target), encoding="utf-8")
    else:
        (run.bundle_dir / "optimization_result.json").write_text(
            json.dumps({"params_66d": params[1], "target": target}), encoding="utf-8"
        )
    if published:
        publish_component_run(run, result_name=f"turbine_{kind}", include_all_files=True)
    return context, run, params


def bind(container, context, refs, payload=None, tool="turbine_geometry_tool"):
    return container.invoke_component_operation(
        "turbine",
        "bind_tool_inputs",
        context=context,
        spec=container.tool_registry.get("turbine", tool),
        payload=payload or {},
        input_refs=refs,
    )


@pytest.mark.parametrize("selector", [{"candidate_id": 7}, {"scheme_index": 2}])
def test_explicit_candidate_maps_to_exact_params_and_original_target(isolated_container, selector):
    c = isolated_container
    context, run, params = setup_source(c)
    values = bind(c, context, {"turbine": {"source_run_id": run.run_id, **selector}})
    assert values["params_66d"] == params[1]
    assert values["scheme_index"] == 2
    assert values["mass_flow_kg_s"] == 0.86
    assert values["expansion_ratio"] == 2.07
    assert values["isentropic_efficiency"] == 0.87
    c.tool_registry.get("turbine", "turbine_geometry_tool").input_model.model_validate(values)


def test_optimization_source_and_explicit_overrides(isolated_container):
    c = isolated_container
    context, run, params = setup_source(c, "optimization")
    ref = {"source_run_id": run.run_id, "candidate_id": 1}
    values = bind(c, context, ref, {"mass_flow_kg_s": 0.9}, "turbine_simulation_tool")
    assert values["params_66d"] == params[1] and values["mass_flow_kg_s"] == 0.9
    assert "scheme_index" not in values
    raw = {"params_66d": params[0]}
    assert bind(c, context, {"source_run_id": "nonexistent"}, raw) == raw
    assert bind(c, context, {}, {"scheme_index": 1}) == {"scheme_index": 1}


@pytest.mark.parametrize(
    "case", ["foreign", "running", "ambiguous", "conflict", "missing_candidate"]
)
def test_invalid_source_is_not_silently_replaced(isolated_container, case):
    c = isolated_container
    context, run, _ = setup_source(c, published=case != "running")
    reference = {"source_run_id": run.run_id, "candidate_id": 7}
    if case == "foreign":
        c.session_registry.save("foreign")
        context = c.execution_context(session_id="foreign", execution_id="request")
    elif case == "ambiguous":
        reference.pop("candidate_id")
    elif case == "conflict":
        reference["scheme_index"] = 1
    elif case == "missing_candidate":
        reference["candidate_id"] = 777
    with pytest.raises(ValueError):
        bind(c, context, {"turbine": reference})


@pytest.mark.parametrize("raw_override", [False, True])
def test_formal_evaluation_records_only_parameter_source_actually_used(
    isolated_container, monkeypatch, raw_override
):
    from engine_agent.engineering.turbine.application import evaluate
    from engine_agent.tooling.contracts import TaskStatus

    c = isolated_container
    source_context, source, params = setup_source(c)
    refs = {"turbine": {"source_run_id": source.run_id, "candidate_id": 7}}
    values = bind(
        c,
        source_context,
        refs,
        {"params_66d": params[0]} if raw_override else {},
        tool="turbine_performance_evaluation_tool",
    )
    monkeypatch.setattr(
        evaluate,
        "predict_performance_from_params",
        lambda *a, **k: {"mass_flow": 0.86, "expansion_ratio": 2.07, "efficiency": 0.87},
    )
    c.session_repository.begin_turn("owner", "evaluation", status="running")
    result = c.invoke_registered_tool(
        "turbine",
        "turbine_performance_evaluation_tool",
        values,
        context=c.execution_context(
            session_id="owner", execution_id="evaluation", metadata={"input_refs": refs}
        ),
    )
    assert result.status is TaskStatus.SUCCESS
    run = c.session_repository.get_run(result.data["run_id"])
    assert run["status"] == "succeeded"
    assert c.session_repository.list_artifacts(run_id=run["run_id"])
    if raw_override:
        assert "source_design_ref" not in run["metadata"]
        assert result.data["params_66d"] == params[0]
    else:
        assert run["metadata"]["source_design_ref"] == {
            "component_id": "turbine",
            "source_run_id": source.run_id,
            "candidate_id": 7,
            "scheme_index": 2,
        }
        assert result.data["params_66d"] == params[1]
