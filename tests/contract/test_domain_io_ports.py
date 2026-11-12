from __future__ import annotations

import ast
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DOMAIN_ROOT = PROJECT_ROOT / "src" / "engine_agent" / "engineering" / "compressor" / "domain"


FORBIDDEN_CALLS = {
    "open",
    "Path.mkdir",
    "Path.open",
    "Path.read_bytes",
    "Path.read_text",
    "Path.write_bytes",
    "Path.write_text",
    "np.load",
    "np.loadtxt",
    "np.genfromtxt",
    "np.fromfile",
    "np.save",
    "np.savetxt",
    "numpy.load",
    "numpy.loadtxt",
    "numpy.genfromtxt",
    "numpy.fromfile",
    "numpy.save",
    "numpy.savetxt",
    "pd.read_csv",
    "pd.read_excel",
    "pd.read_json",
    "pd.read_pickle",
    "pd.read_table",
    "pandas.read_csv",
    "pandas.read_excel",
    "pandas.read_json",
    "pandas.read_pickle",
    "pandas.read_table",
    "plt.savefig",
    "torch.load",
    "torch.save",
    "os.listdir",
    "os.makedirs",
    "os.remove",
    "os.rename",
    "os.replace",
    "os.stat",
    "os.unlink",
    "os.walk",
    "os.path.isfile",
}
FORBIDDEN_ATTRIBUTES = {
    "exists",
    "is_dir",
    "is_file",
    "mkdir",
    "open",
    "read_bytes",
    "read_text",
    "savefig",
    "stat",
    "to_csv",
    "write_bytes",
    "write_text",
}
FORBIDDEN_IMPORT_ROOTS = {"shutil", "subprocess", "tempfile"}


def _call_name(node: ast.Call) -> str:
    parts = []
    current = node.func
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if isinstance(current, ast.Name):
        parts.append(current.id)
    return ".".join(reversed(parts))


def test_compressor_domains_use_ports_for_filesystem_io():
    sources = sorted(DOMAIN_ROOT.rglob("*.py"))
    assert sources, f"领域 I/O 合同未找到 Python 源码：{DOMAIN_ROOT}"
    violations = []
    for source_path in sources:
        tree = ast.parse(source_path.read_text(encoding="utf-8"), filename=str(source_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".", 1)[0] in FORBIDDEN_IMPORT_ROOTS:
                        violations.append(
                            f"{source_path.relative_to(PROJECT_ROOT)}:{node.lineno}:"
                            f"import {alias.name}"
                        )
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module.split(".", 1)[0] in FORBIDDEN_IMPORT_ROOTS:
                    violations.append(
                        f"{source_path.relative_to(PROJECT_ROOT)}:{node.lineno}:"
                        f"from {node.module}"
                    )
            if isinstance(node, ast.Call):
                name = _call_name(node)
                attribute = node.func.attr if isinstance(node.func, ast.Attribute) else None
                if name in FORBIDDEN_CALLS or attribute in FORBIDDEN_ATTRIBUTES:
                    violations.append(
                        f"{source_path.relative_to(PROJECT_ROOT)}:{node.lineno}:{name}"
                    )
    assert violations == []
