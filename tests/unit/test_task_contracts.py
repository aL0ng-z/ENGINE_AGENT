import pytest

from engine_agent.engineering.compressor.contracts import TaskRequest, VersionRef
from engine_agent.engineering.compressor.paths import VersionedPaths
from engine_agent.tooling import TaskResult, TaskStatus


def test_version_reference_is_shared_with_engineering_path_validation():
    reference = VersionRef("task_20260711_120000_ab12", 2, 3)
    assert reference.scheme_key == "task_20260711_120000_ab12::2"
    assert reference.result_prefix == "task_20260711_120000_ab12::2::v3"
    assert reference.result_key("structural") == ("task_20260711_120000_ab12::2::v3::structural")
    VersionedPaths.validate_components(
        reference.task_id,
        reference.scheme_index,
        reference.version,
    )


@pytest.mark.parametrize(
    "values",
    [
        ("../escape", 1, 1),
        ("task_20260711_120000", 0, 1),
        ("task_20260711_120000", 1, True),
    ],
)
def test_version_reference_rejects_unsafe_components(values):
    with pytest.raises(ValueError):
        VersionRef(*values)


def test_task_request_and_result_have_json_ready_stable_contracts():
    request = TaskRequest(
        task_id="task_20260711_120000",
        kind="simulate",
        parameters={"partition": 20},
        target=VersionRef("task_20260711_120000", 1, 2),
    )
    assert request.parameters == {"partition": 20}

    result = TaskResult(
        status=TaskStatus.SUCCESS,
        message="done",
        data={"scheme_index": 1},
        artifacts={"res": "scheme1.res"},
    )
    assert result.to_dict() == {
        "status": "success",
        "message": "done",
        "data": {"scheme_index": 1},
        "artifacts": {"res": "scheme1.res"},
    }


def test_task_contract_rejects_unknown_kind_and_status():
    with pytest.raises(ValueError):
        TaskRequest("task_20260711_120000", "unknown")
    with pytest.raises(ValueError):
        TaskResult("not-a-status")
    with pytest.raises(ValueError):
        VersionRef("task_20260711_120000", 1, 1).result_key("../cfd")
