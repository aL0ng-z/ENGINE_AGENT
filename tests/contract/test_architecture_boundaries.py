import ast
from collections import Counter
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOT = PROJECT_ROOT / "src" / "engine_agent"


def _python_sources(root: Path):
    return [path for path in root.rglob("*.py") if "__pycache__" not in path.parts]


def _absolute_imports(source: Path) -> set[str]:
    imports: set[str] = set()
    tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            imports.add(node.module)
    return imports


def test_packaged_source_never_mutates_import_search_path():
    offenders = []
    for source in _python_sources(PACKAGE_ROOT):
        text = source.read_text(encoding="utf-8")
        if "sys.path.insert" in text or "sys.path.append" in text:
            offenders.append(source.relative_to(PROJECT_ROOT).as_posix())
    assert offenders == []


def test_simulation_layer_does_not_depend_on_web_or_langgraph():
    forbidden = (
        "engine_agent.agents",
        "engine_agent.web",
        "engine_agent.viewer",
        "flask",
        "langgraph",
        "langchain",
    )
    offenders = []
    for source in _python_sources(PACKAGE_ROOT / "engineering"):
        for imported in _absolute_imports(source):
            if any(imported == item or imported.startswith(f"{item}.") for item in forbidden):
                offenders.append((source.relative_to(PROJECT_ROOT).as_posix(), imported))
    assert offenders == []


def test_cfd_monitor_flask_implementation_is_owned_by_web_layer():
    solver = (PACKAGE_ROOT / "engineering" / "compressor" / "cfd" / "atomic_solve.py").read_text(
        encoding="utf-8"
    )
    web_monitor = (PACKAGE_ROOT / "web" / "cfd_monitor.py").read_text(encoding="utf-8")
    assert "from flask" not in solver
    assert "engine_agent.web" not in solver
    assert "monitor_launcher" in solver
    assert "from flask" in web_monitor
    assert "def start_web_monitor" in web_monitor


def test_agent_nodes_do_not_import_workflow_backwards():
    sources = [
        *sorted((PACKAGE_ROOT / "agents" / "compressor").glob("*.py")),
        *sorted((PACKAGE_ROOT / "agents" / "shared").glob("*.py")),
    ]
    for source in sources:
        imports = _absolute_imports(source)
        assert "engine_agent.agents.workflow" not in imports
        assert not any(value.startswith("engine_agent.engineering") for value in imports)


def test_agent_workflow_uses_split_experts_without_legacy_monolith():
    agents_root = PACKAGE_ROOT / "agents"
    workflow_path = agents_root / "workflow.py"
    workflow = workflow_path.read_text(encoding="utf-8")
    assert not (agents_root / "legacy_nodes.py").exists()
    assert not (agents_root / "tools.py").exists()
    assert not (agents_root / "experts").exists()
    assert "from .compressor import" in workflow
    assert "from .shared import" in workflow

    relative_imports = {
        node.module
        for node in ast.parse(workflow, filename=str(workflow_path)).body
        if isinstance(node, ast.ImportFrom) and node.level == 1
    }
    assert relative_imports == {"compressor", "component_expert", "shared", "state"}

    compressor_names = {
        "coordinator",
        "design",
        "evaluation",
        "optimization",
        "planning",
        "prompts",
        "simulation",
        "visualization",
    }
    shared_names = {"callbacks", "chat", "error"}
    assert {path.stem for path in (agents_root / "compressor").glob("*.py")} >= compressor_names
    assert {path.stem for path in (agents_root / "shared").glob("*.py")} >= shared_names

    agent_source = "\n".join(
        path.read_text(encoding="utf-8")
        for root in (agents_root / "compressor", agents_root / "shared")
        for path in root.glob("*.py")
    )
    assert "engine_agent.engineering" not in agent_source
    assert "invoke_registered_tool" in agent_source
    assert not [
        name
        for name in (
            "blade_design_tool",
            "blade_performance_evaluation_tool",
            "blade_optimization_tool",
            "blade_visualization_tool",
            "cfd_simulation_tool",
            "cfd_status_check_tool",
            "cfd_solve_stop_tool",
        )
        if f"{name}.invoke" in agent_source
    ]


def test_expert_tool_calls_are_routed_through_the_application_registry():
    registered_calls = []
    direct_invocations = []
    roots = (PACKAGE_ROOT / "agents" / "compressor", PACKAGE_ROOT / "agents" / "shared")

    for root in roots:
        for source in sorted(root.glob("*.py")):
            tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                if isinstance(node.func, ast.Name) and node.func.id == "invoke_registered_tool":
                    assert len(node.args) >= 2
                    assert isinstance(node.args[0], ast.Constant)
                    assert node.args[0].value == "compressor"
                    assert isinstance(node.args[1], ast.Constant)
                    registered_calls.append((source.name, node.args[1].value))
                if (
                    isinstance(node.func, ast.Attribute)
                    and node.func.attr == "invoke"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id.endswith("_tool")
                ):
                    direct_invocations.append((source.name, node.lineno))

    assert direct_invocations == []
    assert len(registered_calls) == 11
    assert Counter(name for _, name in registered_calls) == {
        "blade_design_tool": 1,
        "blade_performance_evaluation_tool": 4,
        "blade_optimization_tool": 1,
        "blade_visualization_tool": 1,
        "cfd_status_check_tool": 1,
        "cfd_simulation_tool": 1,
        "characteristic_line_tool": 1,
        "structural_simulation_tool": 1,
    }


def test_bootstrap_owns_agent_execution_context_composition():
    bridge = (PACKAGE_ROOT / "agents" / "tool_execution.py").read_text(encoding="utf-8")
    bootstrap = (PACKAGE_ROOT / "bootstrap.py").read_text(encoding="utf-8")
    chat = (PACKAGE_ROOT / "web" / "blueprints" / "chat.py").read_text(encoding="utf-8")

    bridge_imports = {
        node.module for node in ast.parse(bridge).body if isinstance(node, ast.ImportFrom)
    }
    assert "engine_agent.bootstrap" not in bridge_imports
    assert "ApplicationContainer" not in bridge
    assert "def agent_execution_scope" in bootstrap
    assert "use_session_registry(self.session_registry)" in bootstrap
    assert "bind_tool_execution(self.tool_registry, context)" in bootstrap
    assert "services.container.agent_execution_scope" in chat
    assert "bind_tool_execution" not in chat
    assert "ExecutionContext" not in chat


def test_business_layers_do_not_resolve_deprecated_openai_aliases_themselves():
    deprecated = ("OPENAI_API_BASE", 'os.getenv("API_KEY")', 'os.getenv("BASE_URL")')
    offenders = []
    for layer in ("agents", "engineering", "tooling"):
        for source in _python_sources(PACKAGE_ROOT / layer):
            text = source.read_text(encoding="utf-8")
            if any(token in text for token in deprecated):
                offenders.append(source.relative_to(PROJECT_ROOT).as_posix())
    assert offenders == []
