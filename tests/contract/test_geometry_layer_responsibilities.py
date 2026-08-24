from __future__ import annotations

import ast
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
GEOMETRY_ROOT = PROJECT_ROOT / "src" / "engine_agent" / "engineering" / "compressor" / "geometry"


def _module_tree(name: str) -> ast.Module:
    return ast.parse((GEOMETRY_ROOT / name).read_text(encoding="utf-8"))


def _top_level_functions(name: str) -> set[str]:
    return {
        node.name
        for node in _module_tree(name).body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def _geometry_relative_imports(name: str) -> set[str]:
    imports: set[str] = set()
    for node in ast.walk(_module_tree(name)):
        if not isinstance(node, ast.ImportFrom) or node.level == 0:
            continue
        if node.module:
            imports.add(node.module)
        else:
            imports.update(alias.name for alias in node.names)
    return imports


def test_geometry_workflows_are_owned_by_step_not_atomic() -> None:
    workflow_functions = {
        "generate_geometry_for_schemes",
        "generate_geometry_from_params",
        "generate_versioned_geometry",
        "preprocess_geometry",
        "run_exe_sequentially",
        "save_versioned_scheme_csv",
    }

    assert workflow_functions <= _top_level_functions("step.py")
    assert workflow_functions.isdisjoint(_top_level_functions("atomic.py"))


def test_geometry_status_scans_are_owned_by_status_not_atomic() -> None:
    status_functions = {
        "detect_scheme_cfd_status",
        "detect_scheme_structural_status",
        "detect_versioned_scheme_status",
        "find_latest_result_version",
        "get_all_schemes_status",
        "get_latest_csv_file",
        "is_geomturbo_based_on_cfx_seed",
    }

    assert status_functions <= _top_level_functions("status.py")
    assert status_functions.isdisjoint(_top_level_functions("atomic.py"))


def test_geometry_layers_only_depend_downward() -> None:
    assert _geometry_relative_imports("atomic.py").isdisjoint({"step", "status", "stage"})
    assert _geometry_relative_imports("status.py").isdisjoint({"step", "stage"})
    assert _geometry_relative_imports("step.py").isdisjoint({"stage"})

    stage_imports = _geometry_relative_imports("stage.py")
    assert "step" in stage_imports
    assert stage_imports.isdisjoint({"atomic", "status"})
