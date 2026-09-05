"""Audit an EngineAgent 0.3 wheel for release-boundary regressions."""

from __future__ import annotations

import argparse
import ast
import glob
import hashlib
from pathlib import Path, PurePosixPath
import zipfile

FORBIDDEN_PREFIXES = (
    "Tools/",
    "engine_agent/domain/",
    "engine_agent/domains/",
    "engine_agent/infrastructure/",
    "engine_agent/simulation/",
    "engine_agent/tools/",
    "engine_agent/agents/experts/",
)
FORBIDDEN_FILES = {
    "_engine_agent_compat.py",
    "conversation_memory.py",
    "i18n_messages.py",
    "langgraph_multi_agent_config.py",
    "langgraph_multi_agent_nodes.py",
    "langgraph_multi_agent_workflow.py",
    "langgraph_tools.py",
    "web_app_multi_agent.py",
    "engine_agent/agents/legacy_nodes.py",
    "engine_agent/agents/tools.py",
    "engine_agent/engineering/compressor/characteristic/hpc.py",
    "engine_agent/engineering/compressor/models/diffusion_unet.py",
    "engine_agent/engineering/compressor/models/prior_unet.py",
    "engine_agent/engineering/compressor/models/vit.py",
}
FORBIDDEN_IMPORTS = (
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
REQUIRED_PACKAGE_FILES = {
    "engine_agent/bootstrap.py",
    "engine_agent/cli.py",
    "engine_agent/platform/settings.py",
    "engine_agent/tooling/contracts.py",
    "engine_agent/tooling/registry.py",
    "engine_agent/tooling/langchain.py",
    "engine_agent/tooling/mcp.py",
    "engine_agent/engineering/compressor/component.py",
    "engine_agent/engineering/compressor/cfd/centrifugal.py",
    "engine_agent/engineering/compressor/contracts/blade.py",
    "engine_agent/engineering/compressor/contracts/model_input_parameter_ranges.csv",
    "engine_agent/engineering/compressor/geometry/assembly.py",
    "engine_agent/engineering/compressor/models/centrifugal_vit.py",
    "engine_agent/engineering/compressor/models/flow_matching.py",
    "engine_agent/web/app.py",
    "engine_agent/web/static/vendor/PLOTLY-LICENSE.txt",
    "engine_agent/web/static/vendor/plotly-basic-2.27.0.min.js",
    "engine_agent/viewer/app.py",
}
REQUIRED_ENTRY_POINTS = {
    "engine-agent-web": "engine_agent.cli:web_main",
    "engine-agent-viewer": "engine_agent.cli:viewer_main",
    "engine-agent-storage": "engine_agent.cli:storage_main",
}
FORBIDDEN_ENTRY_POINT_NAMES = {"engine-agent-characteristic-hpc"}
FORBIDDEN_ASSET_SUFFIXES = {
    ".exe",
    ".dll",
    ".pth",
    ".npy",
    ".cgns",
    ".def",
    ".res",
    ".trb",
    ".igg",
}


class WheelAuditError(RuntimeError):
    """A wheel violates a 0.3 release boundary."""


def _is_forbidden_import(name: str) -> bool:
    return any(name == item or name.startswith(f"{item}.") for item in FORBIDDEN_IMPORTS)


def _console_entry_points(document: str) -> dict[str, str]:
    """Parse the bounded ``[console_scripts]`` section by entry-point name."""

    section = ""
    result: dict[str, str] = {}
    for raw_line in document.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip()
            continue
        if section != "console_scripts":
            continue
        name, separator, target = line.partition("=")
        name = name.strip()
        target = target.strip()
        if not separator or not name or not target:
            raise WheelAuditError(f"invalid console entry point: {raw_line!r}")
        if name in result:
            raise WheelAuditError(f"duplicate console entry point: {name}")
        result[name] = target
    return result


def audit_wheel(path: Path) -> dict[str, object]:
    wheel = path.resolve(strict=True)
    if wheel.suffix != ".whl" or not zipfile.is_zipfile(wheel):
        raise WheelAuditError(f"not a wheel archive: {wheel}")
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()

    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        name_set = set(names)
        forbidden = sorted(
            name
            for name in names
            if name in FORBIDDEN_FILES
            or any(name.startswith(prefix) for prefix in FORBIDDEN_PREFIXES)
            or name.startswith("var/")
        )
        if forbidden:
            raise WheelAuditError("forbidden wheel entries: " + ", ".join(forbidden))

        missing = sorted(REQUIRED_PACKAGE_FILES - name_set)
        if missing:
            raise WheelAuditError("missing package entries: " + ", ".join(missing))
        plotly_javascript = archive.read(
            "engine_agent/web/static/vendor/plotly-basic-2.27.0.min.js"
        )
        if (
            b"plotly.js (basic - minified) v2.27.0"
            not in plotly_javascript[:512]
        ):
            raise WheelAuditError(
                "bundled Plotly.js is not the basic 2.27.0 distribution"
            )

        metadata_names = [name for name in names if name.endswith(".dist-info/METADATA")]
        if len(metadata_names) != 1:
            raise WheelAuditError("wheel must contain exactly one METADATA file")
        metadata = archive.read(metadata_names[0]).decode("utf-8")
        metadata_fields = {
            key: value.strip()
            for line in metadata.splitlines()
            if ":" in line
            for key, _, value in (line.partition(":"),)
        }
        if (
            metadata_fields.get("Name") != "engine-agent"
            or metadata_fields.get("Version") != "0.3.0"
        ):
            raise WheelAuditError("wheel metadata is not engine-agent 0.3.0")

        entry_names = [name for name in names if name.endswith(".dist-info/entry_points.txt")]
        if len(entry_names) != 1:
            raise WheelAuditError("wheel must contain exactly one entry_points.txt")
        entry_points = archive.read(entry_names[0]).decode("utf-8")
        console_scripts = _console_entry_points(entry_points)
        missing_entries = sorted(
            name
            for name, target in REQUIRED_ENTRY_POINTS.items()
            if console_scripts.get(name) != target
        )
        if missing_entries:
            raise WheelAuditError("missing console entry points: " + ", ".join(missing_entries))
        forbidden_entries = sorted(FORBIDDEN_ENTRY_POINT_NAMES & console_scripts.keys())
        if forbidden_entries:
            raise WheelAuditError(
                "removed console entry points: " + ", ".join(forbidden_entries)
            )

        local_assets = sorted(
            name for name in names if PurePosixPath(name).suffix.lower() in FORBIDDEN_ASSET_SUFFIXES
        )
        if local_assets:
            raise WheelAuditError(
                "local machine assets leaked into wheel: " + ", ".join(local_assets)
            )

        bad_modules = []
        import_offenders = []
        path_mutations = []
        for name in names:
            if not name.startswith("engine_agent/") or not name.endswith(".py"):
                continue
            module_path = PurePosixPath(name)
            if module_path.name != "__init__.py" and module_path.stem != module_path.stem.lower():
                bad_modules.append(name)
            source = archive.read(name).decode("utf-8")
            if "sys.path.insert" in source or "sys.path.append" in source:
                path_mutations.append(name)
            tree = ast.parse(source, filename=name)
            for node in ast.walk(tree):
                imported = []
                if isinstance(node, ast.Import):
                    imported.extend(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported.append(node.module)
                for imported_name in imported:
                    if _is_forbidden_import(imported_name):
                        import_offenders.append(f"{name}:{node.lineno}:{imported_name}")
        if bad_modules:
            raise WheelAuditError("non-lowercase modules: " + ", ".join(bad_modules))
        if path_mutations:
            raise WheelAuditError("sys.path mutation in: " + ", ".join(path_mutations))
        if import_offenders:
            raise WheelAuditError("legacy imports: " + ", ".join(import_offenders))

    return {
        "path": str(wheel),
        "sha256": digest,
        "entry_count": len(names),
    }


def _expand_paths(arguments: list[str]) -> list[Path]:
    resolved = []
    for argument in arguments:
        matches = sorted(glob.glob(argument))
        resolved.extend(Path(match) for match in (matches or [argument]))
    return resolved


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", nargs="+", help="wheel path or glob")
    args = parser.parse_args(argv)
    try:
        reports = [audit_wheel(path) for path in _expand_paths(args.wheel)]
    except (OSError, UnicodeError, SyntaxError, zipfile.BadZipFile, WheelAuditError) as exc:
        print(f"wheel audit failed: {exc}")
        return 1
    for report in reports:
        print(
            f"audited {report['path']}: {report['entry_count']} entries, "
            f"sha256={report['sha256']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
