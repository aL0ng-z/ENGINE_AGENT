"""Static package-boundary checks that do not import optional dependencies."""

from __future__ import annotations

import ast
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOT = PROJECT_ROOT / "src" / "engine_agent"


def _module_name(path: Path) -> str:
    parts = list(path.relative_to(PACKAGE_ROOT).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return "engine_agent" + (f".{'.'.join(parts)}" if parts else "")


def _module_sources() -> dict[str, Path]:
    return {_module_name(path): path for path in PACKAGE_ROOT.rglob("*.py")}


def _resolve_imports(module: str, path: Path, known: set[str]) -> set[str]:
    package = module if path.name == "__init__.py" else module.rsplit(".", 1)[0]
    dependencies: set[str] = set()
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        candidates: list[str] = []
        if isinstance(node, ast.Import):
            candidates.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.split(".")
                if node.level > 1:
                    base = base[: -(node.level - 1)]
                target = ".".join(base + ([node.module] if node.module else []))
            else:
                target = node.module or ""
            if target:
                candidates.append(target)
                candidates.extend(
                    f"{target}.{alias.name}" for alias in node.names if alias.name != "*"
                )

        for candidate in candidates:
            current = candidate
            while current and current not in known:
                current = current.rsplit(".", 1)[0] if "." in current else ""
            if current in known and current != module:
                dependencies.add(current)
    return dependencies


def _dependency_graph() -> dict[str, set[str]]:
    sources = _module_sources()
    known = set(sources)
    return {module: _resolve_imports(module, path, known) for module, path in sources.items()}


def _strongly_connected_components(graph: dict[str, set[str]]) -> list[set[str]]:
    index = 0
    indices: dict[str, int] = {}
    lowlinks: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    components: list[set[str]] = []

    def visit(node: str) -> None:
        nonlocal index
        indices[node] = lowlinks[node] = index
        index += 1
        stack.append(node)
        on_stack.add(node)
        for dependency in graph[node]:
            if dependency not in indices:
                visit(dependency)
                lowlinks[node] = min(lowlinks[node], lowlinks[dependency])
            elif dependency in on_stack:
                lowlinks[node] = min(lowlinks[node], indices[dependency])
        if lowlinks[node] == indices[node]:
            component: set[str] = set()
            while True:
                member = stack.pop()
                on_stack.remove(member)
                component.add(member)
                if member == node:
                    break
            components.append(component)

    for module in graph:
        if module not in indices:
            visit(module)
    return components


def test_packaged_modules_have_no_static_import_cycles():
    cycles = [
        sorted(component)
        for component in _strongly_connected_components(_dependency_graph())
        if len(component) > 1
    ]
    assert cycles == []


def test_low_layers_do_not_import_high_layers_or_legacy_tools():
    forbidden_by_layer = {
        "domains": {"agents", "infrastructure", "viewer", "web"},
        "infrastructure": {"agents", "viewer", "web"},
        "simulation": {"agents", "viewer", "web"},
        "tools": {"agents", "viewer", "web"},
        "agents": {"web"},
        "viewer": {"agents", "web"},
        # Clean Architecture 渐进迁移层（PLAN.md Phase 1）：目录存在才生效。
        "core": {
            "application",
            "orchestration",
            "engineering",
            "tooling",
            "platform",
            "web",
            "viewer",
            "agents",
            "composition",
            "compatibility",
        },
        "application": {
            "orchestration",
            "engineering",
            "tooling",
            "platform",
            "web",
            "viewer",
            "agents",
        },
        "compatibility": set(),
        "orchestration": {"web", "viewer"},
        "engineering": {"agents", "web", "viewer"},
        "composition": set(),
    }
    offenders = []
    for path in PACKAGE_ROOT.rglob("*.py"):
        relative = path.relative_to(PACKAGE_ROOT)
        layer = relative.parts[0] if len(relative.parts) > 1 else ""
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text, filename=str(path))
        for node in ast.walk(tree):
            imported: list[str] = []
            if isinstance(node, ast.Import):
                imported.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.append(node.module)
            for name in imported:
                if name == "Tools" or name.startswith("Tools."):
                    offenders.append((relative.as_posix(), node.lineno, name))
                if name in {"conversation_memory", "i18n_messages"}:
                    offenders.append((relative.as_posix(), node.lineno, name))
                if name.startswith("engine_agent."):
                    target_layer = name.split(".", 2)[1]
                    if target_layer in forbidden_by_layer.get(layer, set()):
                        offenders.append((relative.as_posix(), node.lineno, name))
    assert offenders == []
