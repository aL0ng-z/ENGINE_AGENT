"""Static dependency boundaries for the object-first compressor component."""

from __future__ import annotations

import ast
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOT = PROJECT_ROOT / "src" / "engine_agent"
COMPRESSOR_ROOT = PACKAGE_ROOT / "engineering" / "compressor"


def _imports(path: Path) -> list[tuple[int, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    imports: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.extend((node.lineno, alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.append((node.lineno, node.module))
    return imports


def _relative_imports(path: Path) -> list[tuple[int, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return [
        (node.lineno, node.module or "")
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.level > 0
    ]


def _assert_no_upward_imports(path: Path, forbidden: set[str]) -> None:
    offenders = [
        (lineno, module)
        for lineno, module in _relative_imports(path)
        if any(module == name or module.startswith(f"{name}.") for name in forbidden)
    ]
    assert offenders == [], f"{path.relative_to(PROJECT_ROOT)}: {offenders}"


def test_compressor_domain_does_not_import_high_layers_or_infrastructure() -> None:
    forbidden = (
        "engine_agent.agents",
        "engine_agent.web",
        "engine_agent.viewer",
        "engine_agent.domains",
        "engine_agent.infrastructure",
        "engine_agent.simulation",
        "engine_agent.tools",
        "langchain",
        "langgraph",
        "flask",
    )
    offenders = []
    for source in COMPRESSOR_ROOT.rglob("*.py"):
        for lineno, module in _imports(source):
            if any(module == prefix or module.startswith(f"{prefix}.") for prefix in forbidden):
                offenders.append((source.relative_to(PROJECT_ROOT).as_posix(), lineno, module))
    assert offenders == []


def test_process_and_geometry_file_implementations_live_below_domain() -> None:
    required_layers = {
        "geometry": {"atomic.py", "step.py", "stage.py", "tool.py"},
        "cfd": {
            "atomic_pre.py",
            "atomic_solve.py",
            "atomic_post.py",
            "atomic_stop.py",
            "step_geometry.py",
            "step_batch.py",
            "step_mesh.py",
            "step_solve.py",
            "step_post.py",
            "stage.py",
            "tool.py",
        },
        "structural": {"atomic.py", "step.py", "stage.py", "tool.py"},
        "characteristic": {"atomic.py", "step.py", "stage.py", "tool.py"},
    }
    for feature, expected in required_layers.items():
        root = COMPRESSOR_ROOT / feature
        assert expected <= {path.name for path in root.glob("*.py")}

        for source in root.glob("atomic*.py"):
            _assert_no_upward_imports(source, {"step", "stage", "pipeline"})
        for source in root.glob("step*.py"):
            _assert_no_upward_imports(source, {"stage", "pipeline"})
        for source in root.glob("stage.py"):
            _assert_no_upward_imports(source, {"pipeline"})


def test_atomic_modules_exclude_batch_cli_and_multi_solver_orchestration() -> None:
    """Atomic modules expose one file/solver action per callable, never workflows."""

    cfd_root = COMPRESSOR_ROOT / "cfd"
    structural_atomic = COMPRESSOR_ROOT / "structural" / "atomic.py"
    forbidden_atomic_names = {
        "main",
        "process_one_case",
        "run_in_batches",
        "run_mesh_and_pre_batch",
        "run_single_case",
        "run_solve_batch",
        "run_structural_batch",
        "run_structural_strength_analysis",
    }
    for source in (*sorted(cfd_root.glob("atomic*.py")), structural_atomic):
        source_text = source.read_text(encoding="utf-8")
        tree = ast.parse(source_text, filename=str(source))
        definitions = {
            node.name
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        assert definitions.isdisjoint(forbidden_atomic_names), (
            source.relative_to(PROJECT_ROOT),
            definitions & forbidden_atomic_names,
        )
        imported_modules = {module for _, module in _imports(source)}
        assert imported_modules.isdisjoint({"argparse", "concurrent.futures", "contextvars"}), (
            source.relative_to(PROJECT_ROOT),
            imported_modules,
        )

    structural_atomic_text = structural_atomic.read_text(encoding="utf-8")
    assert "Blade_DTrans.exe" not in structural_atomic_text
    assert "Solve_3D20.exe" not in structural_atomic_text

    structural_step = (COMPRESSOR_ROOT / "structural" / "step.py").read_text(encoding="utf-8")
    cfd_batch_step = (cfd_root / "step_batch.py").read_text(encoding="utf-8")
    assert "Blade_DTrans.exe" in structural_step
    assert "Solve_3D20.exe" in structural_step
    assert "ThreadPoolExecutor" in structural_step
    assert "run_mesh_and_pre_batch" in cfd_batch_step
    assert "run_solve_batch" in cfd_batch_step


def test_bootstrap_wires_domain_owned_side_effect_ports() -> None:
    # Phase 10：装配根迁至 composition/container.py；bootstrap 仅保留 facade re-export。
    container = (PACKAGE_ROOT / "composition" / "container.py").read_text(encoding="utf-8")
    bootstrap = (PACKAGE_ROOT / "bootstrap.py").read_text(encoding="utf-8")
    component = (COMPRESSOR_ROOT / "component.py").read_text(encoding="utf-8")
    assert "build_compressor_component" in container
    assert "component_runtimes" in container
    assert "component_operations" in container
    assert "configure_" not in container
    assert "_configuration_lock" not in container
    assert "from engine_agent.composition.container import" in bootstrap
    assert "CompressorRuntime(" in component
    assert "FilesystemModelAssetLoader" in component
    assert "ConfiguredChatModelFactory" in component
