"""Result-file identity checks used by graceful CFX early termination."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable


@dataclass(frozen=True, slots=True)
class ResultFileFingerprint:
    exists: bool
    size: int
    mtime_ns: int | None


@dataclass(frozen=True, slots=True)
class ResultFileValidation:
    valid: bool
    changed: bool
    loadable: bool
    fingerprint: ResultFileFingerprint
    error: str | None = None


def capture_result_fingerprint(path: str | Path) -> ResultFileFingerprint:
    target = Path(path)
    try:
        stat = target.stat()
    except OSError:
        return ResultFileFingerprint(False, 0, None)
    return ResultFileFingerprint(True, int(stat.st_size), int(stat.st_mtime_ns))


def result_fingerprint_changed(
    before: ResultFileFingerprint,
    after: ResultFileFingerprint,
) -> bool:
    if not after.exists:
        return False
    if not before.exists:
        return True
    return (after.size, after.mtime_ns) != (before.size, before.mtime_ns)


def validate_result_file(
    path: str | Path,
    *,
    before: ResultFileFingerprint,
    load_with_cfx_post: Callable[[Path], bool],
) -> ResultFileValidation:
    """Require a new non-empty file that CFX-Post can load."""

    target = Path(path)
    after = capture_result_fingerprint(target)
    changed = result_fingerprint_changed(before, after)
    if not after.exists:
        return ResultFileValidation(False, False, False, after, "结果文件不存在")
    if after.size <= 0:
        return ResultFileValidation(False, changed, False, after, "结果文件为空")
    if not changed:
        return ResultFileValidation(False, False, False, after, "结果文件未由本次运行更新")
    try:
        loadable = bool(load_with_cfx_post(target))
    except Exception as exc:
        return ResultFileValidation(
            False,
            True,
            False,
            after,
            f"CFX-Post 加载异常: {exc}",
        )
    return ResultFileValidation(
        loadable,
        True,
        loadable,
        after,
        None if loadable else "CFX-Post 无法加载结果文件",
    )


__all__ = [
    "ResultFileFingerprint",
    "ResultFileValidation",
    "capture_result_fingerprint",
    "result_fingerprint_changed",
    "validate_result_file",
]
