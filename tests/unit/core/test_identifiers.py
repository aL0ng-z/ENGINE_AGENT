"""core.identifiers 合同：与旧位置共享同一实现，正则不变。"""

from __future__ import annotations

import pytest

from engine_agent.core.identifiers import (
    validate_artifact_id,
    validate_context_id,
    validate_design_id,
    validate_positive_index,
    validate_run_id,
)
from engine_agent.platform.paths import (
    validate_design_id as legacy_validate_design_id,
)
from engine_agent.platform.paths import validate_run_id as legacy_validate_run_id
from engine_agent.tooling.contracts import TaskResult, TaskStatus


def test_run_id_validation_is_shared_with_platform_paths():
    assert validate_run_id is legacy_validate_run_id
    assert validate_design_id is legacy_validate_design_id
    assert validate_run_id("r_0123456789abcdef") == "r_0123456789abcdef"
    with pytest.raises(ValueError):
        validate_run_id("r_0123456789abcde")  # 15 hex
    with pytest.raises(ValueError):
        validate_run_id("x_0123456789abcdef")
    with pytest.raises(ValueError):
        validate_run_id(None)


def test_context_id_validation_matches_execution_context_rules():
    assert validate_context_id("web", label="session_id") == "web"
    assert validate_context_id("a" * 128, label="turn_id") == "a" * 128
    for invalid in ("", "-leading", "a" * 129, "space inside", 42):
        with pytest.raises(ValueError):
            validate_context_id(invalid, label="ExecutionContext.session_id")


def test_positive_index_validation_rejects_bool_zero_and_overflow():
    assert validate_positive_index(1, label="scheme_index") == 1
    assert validate_positive_index(9999, label="attempt") == 9999
    for invalid in (0, 10000, True, "3", 1.0):
        with pytest.raises(ValueError):
            validate_positive_index(invalid, label="scheme_index")


def test_artifact_id_validation_uses_the_run_id_family_pattern():
    assert validate_artifact_id("a_ffffffffffffffff") == "a_ffffffffffffffff"
    with pytest.raises(ValueError):
        validate_artifact_id("r_ffffffffffffffff")


def test_task_contracts_re_export_the_same_core_types():
    from engine_agent.core.results import TaskResult as CoreTaskResult
    from engine_agent.core.results import TaskStatus as CoreTaskStatus

    assert TaskResult is CoreTaskResult
    assert TaskStatus is CoreTaskStatus

    result = TaskResult(TaskStatus.PARTIAL, "partial", {"run_id": "r_0123456789abcdef"})
    assert result.to_dict() == {
        "status": "partial",
        "message": "partial",
        "data": {"run_id": "r_0123456789abcdef"},
        "artifacts": {},
    }
    # data/artifacts 按构造复制，外部修改不影响内部投影。
    source = {"k": "v"}
    copied = TaskResult(TaskStatus.SUCCESS, data=source)
    source["k"] = "mutated"
    assert dict(copied.data) == {"k": "v"}
