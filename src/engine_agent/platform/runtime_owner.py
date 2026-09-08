"""单机运行目录的进程级所有权；操作系统在进程退出时释放锁。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import BinaryIO


class RuntimeOwner:
    def __init__(self, root: Path, handle: BinaryIO) -> None:
        self.root = root
        self._handle: BinaryIO | None = handle

    @classmethod
    def acquire(cls, root: Path) -> RuntimeOwner:
        root = Path(root).resolve()
        root.mkdir(parents=True, exist_ok=True)
        handle = (root / ".engine-agent.owner").open("a+b")
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            handle.close()
            raise RuntimeError("该运行目录已有运行所有者（runtime owner）") from exc
        return cls(root, handle)

    def assert_owned(self, root: Path) -> None:
        if self._handle is None or self.root != Path(root).resolve():
            raise RuntimeError("恢复必须由当前运行目录的所有者执行")

    def close(self) -> None:
        if self._handle is not None:
            self._handle.close()
            self._handle = None


__all__ = ["RuntimeOwner"]
