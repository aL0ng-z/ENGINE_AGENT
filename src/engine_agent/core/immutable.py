"""工作流 DTO 的递归隔离；在工具/JSON 边界显式 thaw。"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import PurePath
from types import MappingProxyType
from typing import Any


@dataclass(frozen=True, slots=True, init=False, eq=False)
class FrozenMapping(Mapping):
    _data: Mapping

    def __init__(self, value: Mapping) -> None:
        object.__setattr__(
            self, "_data", MappingProxyType({key: freeze(item) for key, item in value.items()})
        )

    def __getitem__(self, key):
        return self._data[key]

    def __iter__(self) -> Iterator:
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)

    def __deepcopy__(self, memo):
        return self


def freeze(value: Any) -> Any:
    if isinstance(value, FrozenMapping):
        return value
    if isinstance(value, Mapping):
        return FrozenMapping(value)
    if isinstance(value, (list, tuple)):
        return tuple(freeze(item) for item in value)
    if isinstance(value, (set, frozenset)):
        return frozenset(freeze(item) for item in value)
    if value is None or isinstance(value, (str, bytes, int, float, bool, Enum, PurePath)):
        return value
    raise TypeError(f"workflow DTO does not support {type(value).__name__}")


def thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: thaw(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [thaw(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return [thaw(item) for item in sorted(value, key=repr)]
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, PurePath):
        return str(value)
    return value


__all__ = ["FrozenMapping", "freeze", "thaw"]
