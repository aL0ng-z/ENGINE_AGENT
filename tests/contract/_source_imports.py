"""将源码中的绝对、相对导入统一解析为完整名称，不导入业务模块。"""

import ast
from pathlib import Path


def source_imports(path: Path, package_root: Path) -> list[tuple[int, str]]:
    package = [package_root.name, *path.relative_to(package_root).parent.parts]
    imports = []
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = package[: len(package) - node.level + 1] if node.level else []
            target = ".".join(base + ([node.module] if node.module else []))
            if target:
                names.append(target)
                names.extend(
                    f"{target}.{alias.name}" for alias in node.names if alias.name != "*"
                )
        imports.extend((node.lineno, name) for name in names)
    return imports
