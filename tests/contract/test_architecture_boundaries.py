import ast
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
    graph_root = PACKAGE_ROOT / "orchestration" / "adapters" / "langgraph"
    sources = [
        *sorted((graph_root / "compressor").glob("*.py")),
        *sorted((graph_root / "shared").glob("*.py")),
    ]
    for source in sources:
        imports = _absolute_imports(source)
        assert "engine_agent.agents.workflow" not in imports
        assert "engine_agent.orchestration.adapters.langgraph.graph" not in imports
        assert not any(value.startswith("engine_agent.engineering") for value in imports)


def test_agent_workflow_uses_split_experts_without_legacy_monolith():
    agents_root = PACKAGE_ROOT / "agents"
    graph_root = PACKAGE_ROOT / "orchestration" / "adapters" / "langgraph"
    workflow_path = graph_root / "graph.py"
    workflow = workflow_path.read_text(encoding="utf-8")
    assert not (agents_root / "legacy_nodes.py").exists()
    assert not (agents_root / "tools.py").exists()
    assert not (agents_root / "experts").exists()
    assert "from engine_agent.orchestration.adapters.langgraph.compressor import" in workflow
    assert "from engine_agent.orchestration.adapters.langgraph.shared import" in workflow
    assert not any(value.startswith("engine_agent.agents") for value in _absolute_imports(workflow_path))
    from engine_agent.agents import workflow as legacy
    from engine_agent.orchestration.adapters.langgraph import graph
    assert legacy is graph

    # Phase 7：state/routing 的实际定义已迁至 orchestration/adapters/langgraph，
    # workflow.py 是薄 graph factory；旧 facade agents.state 不再被相对导入。
    relative_imports = {
        node.module
        for node in ast.parse(workflow, filename=str(workflow_path)).body
        if isinstance(node, ast.ImportFrom) and node.level == 1
    }
    assert relative_imports == set()
    # 路由与状态来自 langgraph adapter（同一实现，旧路径 re-export）。
    assert "from engine_agent.orchestration.adapters.langgraph.routing import" in workflow
    assert "from engine_agent.orchestration.adapters.langgraph.state import" in workflow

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
        for root in (graph_root / "compressor", graph_root / "shared")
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
    graph_root = PACKAGE_ROOT / "orchestration" / "adapters" / "langgraph"
    roots = (graph_root / "compressor", graph_root / "shared")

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
    # Phase 11D：以「工具序列 + 唯一正式执行入口」覆盖原「11 次 invoke_registered_tool」
    # 计数断言——压气机专家经 invoke_registered_tool 调用压气机注册工具，工具集合不变；
    # 不再硬编码各工具的调用次数（新增/减少同一工具的调用不应破坏合同）。
    assert {name for _, name in registered_calls} == {
        "blade_design_tool",
        "blade_performance_evaluation_tool",
        "blade_optimization_tool",
        "blade_visualization_tool",
        "cfd_status_check_tool",
        "cfd_simulation_tool",
        "characteristic_line_tool",
        "structural_simulation_tool",
    }


def test_bootstrap_owns_agent_execution_context_composition():
    bridge = (PACKAGE_ROOT / "tooling" / "adapters" / "agent_execution.py").read_text(encoding="utf-8")
    bootstrap = (PACKAGE_ROOT / "bootstrap.py").read_text(encoding="utf-8")
    container = (PACKAGE_ROOT / "composition" / "container.py").read_text(encoding="utf-8")
    # Phase 9：chat turn 生命周期移出 blueprint；Web 适配器是唯一调用装配根
    # execution scope 的 Web 侧位置，应用用例经端口绑定、不直接构造执行上下文。
    chat_adapter = (PACKAGE_ROOT / "web" / "services" / "chat_turn.py").read_text(encoding="utf-8")
    turn_use_case = (PACKAGE_ROOT / "application" / "turns" / "handle_chat_turn.py").read_text(
        encoding="utf-8"
    )

    bridge_imports = {
        node.module for node in ast.parse(bridge).body if isinstance(node, ast.ImportFrom)
    }
    assert "engine_agent.bootstrap" not in bridge_imports
    assert "engine_agent.composition" not in bridge_imports
    assert "ApplicationContainer" not in bridge
    # Phase 10：装配根迁至 composition/container.py；bootstrap 仅保留 facade re-export。
    assert "def agent_execution_scope" in container
    assert "use_session_registry(self.session_registry)" in container
    assert "bind_tool_execution(self.tool_registry, context)" in container
    assert "from engine_agent.composition.container import" in bootstrap
    assert "def agent_execution_scope" not in bootstrap
    assert "agent_execution_scope" in chat_adapter
    assert "bind_tool_execution" not in chat_adapter
    assert "ExecutionContext" not in chat_adapter
    assert "agent_execution_scope" not in turn_use_case
    assert "bind_tool_execution" not in turn_use_case
    assert "ExecutionContext" not in turn_use_case


def test_cli_obtains_web_factory_without_global_app_module():
    cli = (PACKAGE_ROOT / "cli.py").read_text(encoding="utf-8")
    app = (PACKAGE_ROOT / "web" / "app.py").read_text(encoding="utf-8")
    factory = (PACKAGE_ROOT / "web" / "factory.py").read_text(encoding="utf-8")

    # Phase 10：CLI 直接 import web.factory，不再 import 带全局 app 副作用的 web.app。
    assert "engine_agent.web.factory" in cli
    assert "engine_agent.web.app" not in cli
    # web/app.py 保留 WSGI 合同：re-export + 模块级 app。
    assert "from .factory import create_app" in app
    assert "app = LocalProxy(_get_application)" in app
    assert "recover_runtime=True" in app
    # factory 只定义 create_app，无模块级 app（import 不创建容器）。
    assert "def create_app" in factory
    assert "app = create_app" not in factory


def test_business_layers_do_not_resolve_deprecated_openai_aliases_themselves():
    deprecated = ("OPENAI_API_BASE", 'os.getenv("API_KEY")', 'os.getenv("BASE_URL")')
    offenders = []
    for layer in ("agents", "orchestration", "engineering", "tooling"):
        for source in _python_sources(PACKAGE_ROOT / layer):
            text = source.read_text(encoding="utf-8")
            if any(token in text for token in deprecated):
                offenders.append(source.relative_to(PROJECT_ROOT).as_posix())
    assert offenders == []


# ---------------------------------------------------------------------------
# Clean Architecture 渐进迁移边界（PLAN.md Phase 1）
#
# 以下断言只约束新建目录（core / application / orchestration / composition /
# compatibility）。目录尚不存在时跳过检查，避免在迁移完成前要求旧代码满足
# 最终规则；旧目录的既有断言保持不变。
# ---------------------------------------------------------------------------

_NEW_LAYER_ROOTS = ("core", "application", "orchestration", "composition", "compatibility")


def _new_layer_sources() -> list[Path]:
    sources: list[Path] = []
    for layer in _NEW_LAYER_ROOTS:
        root = PACKAGE_ROOT / layer
        if root.is_dir():
            sources.extend(sorted(root.rglob("*.py")))
    return sources


def test_core_layer_stays_framework_and_layer_pure():
    root = PACKAGE_ROOT / "core"
    if not root.is_dir():
        return
    forbidden = (
        "engine_agent.application",
        "engine_agent.orchestration",
        "engine_agent.engineering",
        "engine_agent.tooling",
        "engine_agent.platform",
        "engine_agent.web",
        "engine_agent.viewer",
        "engine_agent.agents",
        "engine_agent.composition",
        "engine_agent.compatibility",
        "flask",
        "langgraph",
        "langchain",
        "langchain_core",
        "langchain_openai",
        "langchain_anthropic",
        "langmem",
        "pydantic",
        "torch",
    )
    offenders = []
    for source in _python_sources(root):
        for imported in _absolute_imports(source):
            if any(imported == item or imported.startswith(f"{item}.") for item in forbidden):
                offenders.append((source.relative_to(PROJECT_ROOT).as_posix(), imported))
    assert offenders == []


def test_application_layer_does_not_import_implementations_or_frameworks():
    root = PACKAGE_ROOT / "application"
    if not root.is_dir():
        return
    forbidden = (
        "engine_agent.orchestration",
        "engine_agent.engineering",
        "engine_agent.tooling",
        "engine_agent.platform",
        "engine_agent.web",
        "engine_agent.viewer",
        "engine_agent.agents",
        "engine_agent.composition",
        "flask",
        "langgraph",
        "langchain",
        "langchain_core",
        "langchain_openai",
        "langchain_anthropic",
        "langmem",
        "torch",
    )
    offenders = []
    for source in _python_sources(root):
        for imported in _absolute_imports(source):
            if any(imported == item or imported.startswith(f"{item}.") for item in forbidden):
                offenders.append((source.relative_to(PROJECT_ROOT).as_posix(), imported))
    assert offenders == []


def test_orchestration_planning_does_not_import_web_or_viewer():
    root = PACKAGE_ROOT / "orchestration" / "planning"
    if not root.is_dir():
        return
    forbidden = (
        "engine_agent.web",
        "engine_agent.viewer",
        "flask",
    )
    offenders = []
    for source in _python_sources(root):
        for imported in _absolute_imports(source):
            if any(imported == item or imported.startswith(f"{item}.") for item in forbidden):
                offenders.append((source.relative_to(PROJECT_ROOT).as_posix(), imported))
    assert offenders == []


def test_langgraph_imports_are_confined_to_the_langgraph_adapter():
    orchestration_root = PACKAGE_ROOT / "orchestration"
    if not orchestration_root.is_dir():
        return
    offenders = []
    adapter_root = orchestration_root / "adapters" / "langgraph"
    for source in _python_sources(orchestration_root):
        in_adapter = adapter_root in source.parents
        for imported in _absolute_imports(source):
            is_langgraph = imported == "langgraph" or imported.startswith("langgraph.")
            if is_langgraph and not in_adapter:
                offenders.append((source.relative_to(PROJECT_ROOT).as_posix(), imported))
    assert offenders == []


def test_new_layers_do_not_import_legacy_agent_facades():
    legacy_facades = ("engine_agent.agents.component_expert",)
    offenders = []
    for source in _new_layer_sources():
        if source.parent == PACKAGE_ROOT / "compatibility":
            continue
        for imported in _absolute_imports(source):
            if any(imported == item or imported.startswith(f"{item}.") for item in legacy_facades):
                offenders.append((source.relative_to(PROJECT_ROOT).as_posix(), imported))
    assert offenders == []


def test_composition_may_import_all_layers():
    # composition 是最终装配根：允许导入任意 engine_agent 层。
    # 此测试固化该例外，防止其他新层模仿 composition 的宽依赖。
    composition_root = PACKAGE_ROOT / "composition"
    if not composition_root.is_dir():
        return
    for source in _python_sources(composition_root):
        text = source.read_text(encoding="utf-8")
        assert "sys.path.insert" not in text
        assert "sys.path.append" not in text


def test_component_domains_stay_free_of_tooling_platform_and_frameworks():
    # Phase 12：domain 只能依赖 core、标准库与数值领域必需的 NumPy/SciPy；
    # 不得依赖 ToolRegistry（tooling）、平台实现、Agent/Web/Viewer 或框架。
    forbidden = (
        "engine_agent.tooling",
        "engine_agent.platform",
        "engine_agent.agents",
        "engine_agent.web",
        "engine_agent.viewer",
        "flask",
        "langgraph",
        "langchain",
        "torch",
    )
    offenders = []
    for component in ("performance", "compressor", "combustion", "turbine"):
        domain_root = PACKAGE_ROOT / "engineering" / component / "domain"
        if not domain_root.is_dir():
            continue
        for source in _python_sources(domain_root):
            for imported in _absolute_imports(source):
                if any(imported == item or imported.startswith(f"{item}.") for item in forbidden):
                    offenders.append((source.relative_to(PROJECT_ROOT).as_posix(), imported))
    assert offenders == []


def test_new_layers_do_not_use_component_operations_string_locator():
    # Phase 12：Phase 11D 以类型化端口替代 ``metadata["component_operations"][name]``
    # 字符串服务定位器；新应用/编排/工程 domain+application 代码不得继续新增该定位器。
    roots = []
    for layer in ("application", "orchestration"):
        root = PACKAGE_ROOT / layer
        if root.is_dir():
            roots.append(root)
    for component in ("performance", "compressor", "combustion", "turbine"):
        for sub in ("domain", "application"):
            root = PACKAGE_ROOT / "engineering" / component / sub
            if root.is_dir():
                roots.append(root)

    offenders = []
    for root in roots:
        for source in sorted(root.rglob("*.py")):
            tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
            for node in ast.walk(tree):
                if isinstance(node, ast.Subscript):
                    key = node.slice
                    if isinstance(key, ast.Constant) and key.value == "component_operations":
                        offenders.append((source.relative_to(PROJECT_ROOT).as_posix(), node.lineno))
                elif isinstance(node, ast.Call):
                    if (
                        isinstance(node.func, ast.Attribute)
                        and node.func.attr == "get"
                        and node.args
                    ):
                        first = node.args[0]
                        if (
                            isinstance(first, ast.Constant)
                            and first.value == "component_operations"
                        ):
                            offenders.append(
                                (source.relative_to(PROJECT_ROOT).as_posix(), node.lineno)
                            )
    assert offenders == []
