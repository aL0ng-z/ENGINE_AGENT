from __future__ import annotations

import ast
from pathlib import Path

from engine_agent.engineering.compressor.component import TOOL_NAMES

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOT = PROJECT_ROOT / "src" / "engine_agent"
COMPRESSOR_ROOT = PACKAGE_ROOT / "engineering" / "compressor"


def test_each_langchain_wrapper_is_owned_by_its_lowercase_tool_module(tmp_path):
    from engine_agent.bootstrap import create_application_container
    from engine_agent.platform import Settings
    from engine_agent.tooling.langchain import registry_to_structured_tools

    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    container = create_application_container(
        settings,
        viewer_launcher=lambda **_kwargs: True,
        monitor_launcher=lambda *_args, **_kwargs: None,
    )
    context = container.execution_context(
        session_id="tool-layer",
        task_id="task_20260720_150000",
    )
    specs = container.registry.query(component="compressor")
    tools = registry_to_structured_tools(
        container.registry,
        context,
        component="compressor",
    )

    assert tuple(spec.name for spec in specs) == TOOL_NAMES
    assert tuple(tool.name for tool in tools) == TOOL_NAMES
    assert all(tool.args_schema is spec.input_model for tool, spec in zip(tools, specs))
    for feature in (
        "design",
        "evaluation",
        "visualization",
        "optimization",
        "geometry",
        "cfd",
        "characteristic",
        "structural",
    ):
        assert (COMPRESSOR_ROOT / feature / "tool.py").is_file()


def test_formal_compressor_tool_layer_has_no_agent_or_legacy_dependencies():
    offenders = []
    forbidden = (
        "engine_agent.agents",
        "engine_agent.web",
        "engine_agent.viewer",
        "engine_agent.domains",
        "engine_agent.infrastructure",
        "engine_agent.simulation",
        "engine_agent.tools",
        "langchain",
    )
    tool_sources = sorted(COMPRESSOR_ROOT.glob("*/tool.py"))
    assert len(tool_sources) == 8
    for path in tool_sources:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        for node in ast.walk(tree):
            imported = []
            if isinstance(node, ast.Import):
                imported.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.append(node.module)
            for name in imported:
                if any(name == item or name.startswith(f"{item}.") for item in forbidden):
                    offenders.append((path.name, node.lineno, name))
        assert "sys.path.insert" not in source
        assert "sys.path.append" not in source
    assert offenders == []


def test_simulation_tool_services_are_feature_local():
    assert not (COMPRESSOR_ROOT / "tool_service.py").exists()

    local_implementations = {
        "geometry": ("stage", {"geometry_preprocessing_tool"}),
        "cfd": (
            "service",
            {"cfd_simulation_tool", "cfd_solve_stop_tool", "cfd_status_check_tool"},
        ),
        "characteristic": ("service", {"characteristic_line_tool"}),
        "structural": (
            "service",
            {"structural_simulation_tool", "structural_status_check_tool"},
        ),
    }
    discovered_tools = set()
    for feature, (implementation_module, expected_tools) in local_implementations.items():
        feature_root = COMPRESSOR_ROOT / feature
        tool_path = feature_root / "tool.py"
        tree = ast.parse(tool_path.read_text(encoding="utf-8"), filename=str(tool_path))
        local_imports = {
            node.module
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.level == 1
        }
        assert local_imports == {implementation_module}
        if implementation_module == "service":
            assert (feature_root / "service.py").is_file()

        imported_tools = {
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
            and node.level == 1
            and node.module == implementation_module
            for alias in node.names
            if alias.name.endswith("_tool")
        }
        defined_tools = {
            node.name
            for node in tree.body
            if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef))
            and node.name.endswith("_tool")
        }
        assert imported_tools | defined_tools == expected_tools
        discovered_tools.update(expected_tools)

    assert len(discovered_tools) == 7


def test_agents_tools_temporary_forwarder_is_removed():
    assert not (PACKAGE_ROOT / "agents" / "tools.py").exists()
    assert not (PACKAGE_ROOT / "tools").exists()
    assert (PACKAGE_ROOT / "tooling" / "langchain.py").is_file()
