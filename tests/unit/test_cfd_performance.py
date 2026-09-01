from __future__ import annotations

import platform
from pathlib import Path
from types import SimpleNamespace

from pydantic import BaseModel
import pytest

from engine_agent.agents.session import ConversationMemory
from engine_agent.bootstrap import create_application_container
from engine_agent.engineering.compressor.component import _runtime_bound_spec
from engine_agent.engineering.compressor.cfd import atomic_post, step_post
from engine_agent.engineering.compressor.cfd.performance import (
    read_cfd_performance_tsv,
    resolve_cfd_performance_artifact,
    resolve_latest_cfd_performance_artifact,
)
from engine_agent.platform import Settings
from engine_agent.tooling import ExecutionContext, TaskResult, TaskStatus, ToolSpec


@pytest.mark.parametrize(
    ("content", "diagnostic"),
    [
        ("", "至少需要表头和一行数据"),
        (
            "IsEff2\tMassOut\n0.76 [-]\t0.83 [kg/s]\n",
            "缺少字段: PressRatio",
        ),
        (
            "IsEff2\tMassOut\tPressRatio\n" "NaN [-]\t0.83 [kg/s]\t4.67 [-]\n",
            "必须为有限数",
        ),
    ],
)
def test_cfd_performance_parser_rejects_empty_missing_and_nonfinite_values(
    tmp_path: Path,
    content: str,
    diagnostic: str,
) -> None:
    performance_file = tmp_path / "performance.txt"
    performance_file.write_text(content, encoding="utf-8")

    with pytest.raises(ValueError, match=diagnostic):
        read_cfd_performance_tsv(performance_file)


def _container(tmp_path: Path):
    settings = Settings.from_env(
        {"ENGINE_AGENT_DATA_DIR": "runtime"},
        project_root=tmp_path,
        warn_legacy=False,
    )
    return create_application_container(settings)


def test_post_processing_publishes_canonical_finite_performance(
    monkeypatch,
    tmp_path: Path,
) -> None:
    container = _container(tmp_path)
    runtime = container.component_runtime("compressor")
    context = container.execution_context(
        session_id="session_post",
        execution_id="exec_post",
        turn_id="turn_post",
    )
    result_file = tmp_path / "case.res"
    result_file.write_text("result", encoding="utf-8")
    monkeypatch.setattr(platform, "system", lambda: "Windows")

    def export(*, output_dir, **_kwargs):
        output = Path(output_dir)
        for span in atomic_post.CFD_SPANS:
            atomic_post._write_dry_run_flow(
                output / atomic_post.flow_filename(span), span
            )
        (output / "performance.txt").write_text(
            "IsEff2\tMassOut\tPressRatio\n" "0.7608 [-]\t0.8293 [kg s^-1]\t4.671 [-]\n",
            encoding="utf-8",
        )

    monkeypatch.setattr(atomic_post, "run_cfx_post_export", export)

    result = step_post.run_post_processing(
        str(result_file),
        scheme_index=1,
        task_timestamp="20260727_120000",
        task_id="task_20260727_120000",
        version=1,
        runtime=runtime,
        context=context,
    )

    assert result["status"] == "success"
    assert result["performance"] == {
        "IsEff2": 0.7608,
        "MassOut": 0.8293,
        "PressRatio": 4.671,
    }


def test_post_processing_uses_centrifugal_default_flow_variables(
    monkeypatch,
    tmp_path: Path,
) -> None:
    container = _container(tmp_path)
    runtime = container.component_runtime("compressor")
    context = container.execution_context(
        session_id="session_post_variables",
        execution_id="exec_post_variables",
        turn_id="turn_post_variables",
    )
    result_file = tmp_path / "case.res"
    result_file.write_text("result", encoding="utf-8")
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    captured: dict[str, object] = {}

    def export(*, output_dir, **kwargs):
        captured.update(kwargs)
        output = Path(output_dir)
        for span in atomic_post.CFD_SPANS:
            atomic_post._write_dry_run_flow(
                output / atomic_post.flow_filename(span), span
            )
        (output / "performance.txt").write_text(
            "IsEff2\tMassOut\tPressRatio\n0.76\t0.86\t4.67\n",
            encoding="utf-8",
        )

    monkeypatch.setattr(atomic_post, "run_cfx_post_export", export)

    result = step_post.run_post_processing(
        str(result_file),
        scheme_index=1,
        task_timestamp="20260826_120000",
        task_id="task_20260826_120000",
        version=1,
        runtime=runtime,
        context=context,
    )

    assert result["status"] == "success"
    assert "variables" not in captured
    assert "Wall Distance" not in atomic_post.DEFAULT_POST_VARIABLES


def test_cfx_post_rejects_semantic_failure_and_clears_stale_outputs(
    monkeypatch,
    tmp_path: Path,
) -> None:
    container = _container(tmp_path)
    runtime = container.component_runtime("compressor")
    context = container.execution_context(
        session_id="session_post_semantic_failure",
        execution_id="exec_post_semantic_failure",
        turn_id="turn_post_semantic_failure",
    )
    result_file = tmp_path / "case.res"
    result_file.write_text("result", encoding="utf-8")
    output = tmp_path / "post"
    output.mkdir()
    stale_outputs = [
        output / "performance.txt",
        *(output / atomic_post.flow_filename(span) for span in atomic_post.CFD_SPANS),
    ]
    for path in stale_outputs:
        path.write_text("stale", encoding="utf-8")

    class SemanticFailureRunner:
        def __init__(self, **_kwargs):
            pass

        def run_batch(self, *_args, expected_outputs=(), **_kwargs):
            assert all(not Path(path).exists() for path in expected_outputs)
            for path in expected_outputs:
                Path(path).write_text("new but invalid", encoding="utf-8")
            return SimpleNamespace(
                succeeded=True,
                stdout=(
                    'Batch run of "case.cse" failed due to the following errors:\n'
                    "semantic export failure"
                ),
                stderr="",
                launch_error=None,
            )

    monkeypatch.setattr(atomic_post, "CfxRunner", SemanticFailureRunner)

    with runtime.bind(context), pytest.raises(
        RuntimeError, match="semantic export failure"
    ):
        atomic_post.run_cfx_post_export(
            str(result_file),
            str(output),
            cfx_post_exe="cfx5post",
        )


def test_post_processing_missing_performance_file_is_an_error(
    monkeypatch,
    tmp_path: Path,
) -> None:
    container = _container(tmp_path)
    runtime = container.component_runtime("compressor")
    context = container.execution_context(
        session_id="session_post_missing",
        execution_id="exec_post_missing",
        turn_id="turn_post_missing",
    )
    result_file = tmp_path / "case.res"
    result_file.write_text("result", encoding="utf-8")
    monkeypatch.setattr(platform, "system", lambda: "Windows")

    def export(*, output_dir, **_kwargs):
        Path(output_dir, "0.5_flow.csv").write_text("flow", encoding="utf-8")

    monkeypatch.setattr(atomic_post, "run_cfx_post_export", export)

    result = step_post.run_post_processing(
        str(result_file),
        scheme_index=1,
        task_timestamp="20260727_120001",
        task_id="task_20260727_120001",
        version=1,
        runtime=runtime,
        context=context,
    )

    assert result["status"] == "error"
    assert "未生成 performance.txt" in result["message"]
    assert "performance" not in result


class _CfdInput(BaseModel):
    task_id: str
    scheme_index: int = 1
    version: int = 1


def test_managed_characteristic_publishes_each_solver_output_with_case_metadata(
    tmp_path: Path,
) -> None:
    container = _container(tmp_path)
    session_id = "session_characteristic_outputs"
    turn_id = "turn_characteristic_outputs"
    with container.session_repository.unit_of_work() as uow:
        uow.save_memory(session_id, ConversationMemory(), expected_revision=0)
        uow.begin_turn(session_id, turn_id, status="running")
    context = container.execution_context(
        session_id=session_id,
        execution_id="exec_characteristic_outputs",
        turn_id=turn_id,
    )

    def handler(payload: _CfdInput, managed: ExecutionContext) -> TaskResult:
        output_dir = (
            Path(managed.metadata["compressor_paths"].geometry_dir)
            / "characteristic_results"
            / payload.task_id
        )
        output_dir.mkdir(parents=True)
        cases = []
        for index, case_id in enumerate(("point-case-a", "point-case-b"), start=1):
            out_file = output_dir / f"point_{index}.out"
            out_file.write_text("CFD Solver finished\n", encoding="utf-8")
            cases.append({"case_id": case_id, "out_file": str(out_file)})
        return TaskResult(
            TaskStatus.SUCCESS,
            data={
                "status": "success",
                "monitor_id": "cfx-characteristic-test",
                "convergence_cases": cases,
            },
        )

    spec = ToolSpec(
        name="characteristic_line_tool",
        component="compressor",
        capability="simulation",
        input_model=_CfdInput,
        handler=handler,
    )
    result = _runtime_bound_spec(
        spec,
        container.component_runtime("compressor"),
    ).invoke(
        {
            "task_id": "task_20260727_120001",
            "scheme_index": 1,
            "version": 1,
        },
        context,
    )

    assert result.status is TaskStatus.SUCCESS
    assert all(
        case["out_file"].startswith("/api/artifacts/a_")
        for case in result.data["convergence_cases"]
    )
    artifacts = container.session_repository.list_artifacts(
        run_id=result.data["run_id"],
    )
    outputs = {
        record["metadata"].get("monitor_case_id"): record
        for record in artifacts
        if Path(record["name"]).suffix.lower() == ".out"
    }
    assert set(outputs) == {"point-case-a", "point-case-b"}
    assert all(record["role"] == "log" for record in outputs.values())
    assert all(
        record["metadata"].get("monitor_id") == "cfx-characteristic-test"
        for record in outputs.values()
    )


def test_managed_cfd_keeps_structured_performance_and_publishes_trusted_file(
    tmp_path: Path,
) -> None:
    container = _container(tmp_path)
    session_id = "session_performance_artifact"
    turn_id = "turn_performance_artifact"
    with container.session_repository.unit_of_work() as uow:
        uow.save_memory(session_id, ConversationMemory(), expected_revision=0)
        uow.begin_turn(session_id, turn_id, status="running")
    context = container.execution_context(
        session_id=session_id,
        execution_id="exec_performance_artifact",
        turn_id=turn_id,
    )

    def handler(payload: _CfdInput, managed: ExecutionContext) -> TaskResult:
        flowfield = (
            Path(managed.metadata["compressor_paths"].geometry_dir)
            / "cfd_results"
            / payload.task_id
            / f"scheme{payload.scheme_index}_v{payload.version}"
            / "flow_field"
        )
        flowfield.mkdir(parents=True)
        performance_file = flowfield / "performance.txt"
        performance_file.write_text(
            "IsEff2\tMassOut\tPressRatio\n" "0.7608 [-]\t0.8293 [kg/s]\t4.671 [-]\n",
            encoding="utf-8",
        )
        return TaskResult(
            TaskStatus.SUCCESS,
            data={
                "status": "success",
                "results": {
                    "post": {
                        "status": "success",
                        "performance": {
                            "IsEff2": 0.7608,
                            "MassOut": 0.8293,
                            "PressRatio": 4.671,
                        },
                        "performance_file": str(performance_file),
                    }
                },
            },
        )

    spec = ToolSpec(
        name="cfd_simulation_tool",
        component="compressor",
        capability="simulation",
        input_model=_CfdInput,
        handler=handler,
    )
    result = _runtime_bound_spec(
        spec,
        container.component_runtime("compressor"),
    ).invoke(
        {
            "task_id": "task_20260727_120002",
            "scheme_index": 1,
            "version": 1,
        },
        context,
    )

    post = result.data["results"]["post"]
    assert post["performance"] == {
        "IsEff2": 0.7608,
        "MassOut": 0.8293,
        "PressRatio": 4.671,
    }
    assert post["performance_file"].startswith("/api/artifacts/a_")
    manager = context.metadata["run_manager"]
    assert (
        resolve_cfd_performance_artifact(
            manager,
            session_id=session_id,
            run_id=result.data["run_id"],
            artifact_reference=post["performance_file"],
        )
        == post["performance"]
    )
    assert (
        resolve_cfd_performance_artifact(
            manager,
            session_id=session_id,
            run_id=result.data["run_id"],
        )
        == post["performance"]
    )
    assert (
        resolve_latest_cfd_performance_artifact(
            manager,
            session_id=session_id,
            design_task_id="task_20260727_120002",
            scheme_index=1,
            design_version=1,
        )
        == post["performance"]
    )
    newer_solve_only = manager.rerun(
        result.data["run_id"],
        turn_id=turn_id,
        execution_id="exec_performance_solve_only",
    )
    manager.transition(newer_solve_only.run_id, "succeeded", stage="terminal")
    assert (
        resolve_latest_cfd_performance_artifact(
            manager,
            session_id=session_id,
            design_task_id="task_20260727_120002",
            scheme_index=1,
            design_version=1,
        )
        == post["performance"]
    )
    assert (
        container.invoke_component_operation(
            "compressor",
            "resolve_cfd_performance",
            context=context,
            design_task_id="task_20260727_120002",
            scheme_index=1,
            design_version=1,
        )
        == post["performance"]
    )
    with pytest.raises(ValueError, match="requested session"):
        resolve_cfd_performance_artifact(
            manager,
            session_id="session_other",
            run_id=result.data["run_id"],
            artifact_reference=post["performance_file"],
        )
    with pytest.raises(ValueError, match="HTTP URLs"):
        resolve_cfd_performance_artifact(
            manager,
            session_id=session_id,
            run_id=result.data["run_id"],
            artifact_reference="https://example.invalid/performance.txt",
        )
