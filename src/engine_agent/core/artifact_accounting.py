"""按不重叠的产物路径统计大小，不访问文件内容或修改登记记录。"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import os
from pathlib import PurePosixPath
from typing import Any


def non_overlapping_artifacts(
    records: Iterable[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    """保留最外层目录和独立文件；目录大小已包含其下所有子产物。"""

    paths = [
        (
            PurePosixPath(
                os.path.normcase(str(record["relative_path"])).replace("\\", "/")
            ).parts,
            record,
        )
        for record in records
    ]
    paths.sort(key=lambda item: (len(item[0]), item[0], not item[1].get("is_directory")))
    seen: set[tuple[str, ...]] = set()
    directories: set[tuple[str, ...]] = set()
    selected = []
    for parts, record in paths:
        if parts in seen or any(parts[:length] in directories for length in range(1, len(parts))):
            continue
        selected.append(record)
        seen.add(parts)
        if record.get("is_directory"):
            directories.add(parts)
    return selected


__all__ = ["non_overlapping_artifacts"]
