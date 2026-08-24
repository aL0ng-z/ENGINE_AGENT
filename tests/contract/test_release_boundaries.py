"""0.3 source and distribution boundaries contain only the object-first package."""

from __future__ import annotations

import ast
from pathlib import Path
import stat

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOT = PROJECT_ROOT / "src" / "engine_agent"
SCANNED_ROOTS = tuple(
    PROJECT_ROOT / name for name in (".github", "docs", "resources", "scripts", "src", "tests")
)
CACHE_DIRECTORY_NAMES = {
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".idea",
    ".vscode",
}
MACHINE_ASSET_SUFFIXES = {
    ".bcs",
    ".cgns",
    ".def",
    ".dll",
    ".exe",
    ".igg",
    ".npy",
    ".pt",
    ".pth",
    ".qualityreport",
    ".res",
    ".trb",
    ".x_t",
}


def _imports(root: Path):
    for source in root.rglob("*.py"):
        tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    yield source, alias.name
            elif isinstance(node, ast.ImportFrom) and node.module:
                yield source, node.module


def test_production_package_has_no_legacy_imports_or_sys_path_mutation():
    forbidden = (
        "Tools",
        "conversation_memory",
        "i18n_messages",
        "langgraph_multi_agent_config",
        "langgraph_multi_agent_nodes",
        "langgraph_multi_agent_workflow",
        "langgraph_tools",
        "web_app_multi_agent",
        "engine_agent.domain",
        "engine_agent.domains",
        "engine_agent.infrastructure",
        "engine_agent.simulation",
        "engine_agent.tools",
        "engine_agent.agents.experts",
        "engine_agent.agents.legacy_nodes",
        "engine_agent.agents.tools",
    )
    offenders = []
    for source, imported in _imports(PACKAGE_ROOT):
        if any(imported == item or imported.startswith(f"{item}.") for item in forbidden):
            offenders.append((source.relative_to(PROJECT_ROOT).as_posix(), imported))
    assert offenders == []

    path_mutations = []
    for source in PACKAGE_ROOT.rglob("*.py"):
        text = source.read_text(encoding="utf-8")
        if "sys.path.insert" in text or "sys.path.append" in text:
            path_mutations.append(source.relative_to(PROJECT_ROOT).as_posix())
    assert path_mutations == []


def test_package_modules_and_legacy_packages_are_lowercase_or_removed():
    uppercase = [
        path.relative_to(PACKAGE_ROOT).as_posix()
        for path in PACKAGE_ROOT.rglob("*.py")
        if path.name != "__init__.py" and path.stem != path.stem.lower()
    ]
    assert uppercase == []
    for removed in ("domain", "domains", "infrastructure", "simulation", "tools"):
        assert not (PACKAGE_ROOT / removed).exists()
    assert not (PACKAGE_ROOT / "agents" / "experts").exists()
    for required in ("agents", "engineering", "platform", "tooling", "web", "viewer"):
        assert (PACKAGE_ROOT / required).is_dir()
    assert not (PACKAGE_ROOT / "agents" / "legacy_nodes.py").exists()
    assert not (PACKAGE_ROOT / "agents" / "tools.py").exists()


def test_pyproject_installs_only_the_standard_package():
    configuration = (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'version = "0.3.0"' in configuration
    assert 'where = ["src"]' in configuration
    assert 'include = ["engine_agent", "engine_agent.*"]' in configuration
    assert "py-modules" not in configuration
    assert '"Tools"' not in configuration


def test_checkout_root_contains_no_cache_legacy_or_machine_local_assets():
    allowed_top_level_directories = {
        # Local assistant/editor state; ignored by Git (see .gitignore) and
        # absent from clean checkouts, but tolerated in working copies.
        ".claude",
        ".idea",
        ".vscode",
        ".git",
        # Optional CI configuration; local-only workflows may omit it.
        ".github",
        # Ignored packaging staging output; absent from clean checkouts.
        "build",
        # Ignored local diagnostics and scratch output; absent from clean checkouts.
        "tmp",
        "docs",
        "scripts",
        "src",
        "tests",
        "var",
    }
    required_source_directories = {
        "docs",
        "scripts",
        "src",
        "tests",
    }
    actual_top_level_directories = {path.name for path in PROJECT_ROOT.iterdir() if path.is_dir()}
    assert required_source_directories <= actual_top_level_directories
    assert actual_top_level_directories <= allowed_top_level_directories

    allowed_top_level_files = {
        ".env",
        ".env.example",
        ".gitattributes",
        ".gitignore",
        "AGENTS.md",
        "CLAUDE.md",
        "PLAN.md",
        "README.md",
        "pyproject.toml",
    }
    optional_local_files = {".env", "AGENTS.md", "CLAUDE.md", "PLAN.md"}
    required_top_level_files = allowed_top_level_files - optional_local_files
    actual_top_level_files = {path.name for path in PROJECT_ROOT.iterdir() if path.is_file()}
    assert required_top_level_files <= actual_top_level_files
    assert actual_top_level_files <= allowed_top_level_files

    legacy_roots = {
        "Tools",
        "Web_flow _visualization_V3",
        "all_file_path",
        "geometry_generate",
        "outputs",
        "sessions",
        "static",
    }
    assert not (legacy_roots & actual_top_level_directories)

    violations = []
    for root in SCANNED_ROOTS:
        if not root.exists():
            continue
        for path in (root, *root.rglob("*")):
            relative = path.relative_to(PROJECT_ROOT).as_posix()
            if relative == "src/engine_agent.egg-info":
                # Ignored metadata generated by local package builds.
                continue
            if path.name in CACHE_DIRECTORY_NAMES or path.name.endswith(".egg-info"):
                violations.append(f"cache-or-metadata:{relative}")
                continue
            if path.name == ".DS_Store":
                violations.append(f"local-metadata:{relative}")
            try:
                attributes = getattr(path.lstat(), "st_file_attributes", 0)
            except OSError as exc:
                violations.append(f"unreadable:{relative}:{exc}")
                continue
            reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
            if path.is_symlink() or attributes & reparse_flag:
                violations.append(f"reparse-point:{relative}")
            if path.is_file() and path.suffix.lower() in MACHINE_ASSET_SUFFIXES:
                violations.append(f"machine-asset:{relative}")

    assert violations == []
