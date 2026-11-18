"""Strict, versioned JSON codec for resumable LangGraph checkpoints."""

from __future__ import annotations

from datetime import date, datetime
import json
import os
from pathlib import Path, PurePath
from typing import Any, Callable, Mapping

from langchain_core.messages import BaseMessage, messages_from_dict, messages_to_dict

try:  # NumPy is a project dependency, but keeping import failure explicit helps tooling.
    import numpy as np
except ImportError:  # pragma: no cover - exercised only by dependency inspection tools.
    np = None  # type: ignore[assignment]


CHECKPOINT_CODEC_VERSION = 1
MAX_CHECKPOINT_BYTES = 8 * 1024 * 1024
CHECKPOINT_STAGES = frozenset(
    {"accepted", "planned", "before_tool", "after_tool", "waiting", "terminal"}
)
_TYPE_KEY = "__turbo_checkpoint_type__"


class CheckpointCodecError(ValueError):
    """Base class for checkpoint encoding and decoding failures."""


class UnsupportedCheckpointValue(TypeError):
    """Raised when checkpoint state contains a value outside the allow-list."""


class CheckpointTooLargeError(CheckpointCodecError):
    """Raised when a serialized checkpoint exceeds the configured hard limit."""


def validate_checkpoint_stage(stage: str) -> str:
    """Return a valid persistence stage or reject an unbounded stage name."""

    if stage not in CHECKPOINT_STAGES:
        allowed = ", ".join(sorted(CHECKPOINT_STAGES))
        raise ValueError(f"checkpoint stage 必须是以下值之一: {allowed}")
    return stage


def _strict_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise CheckpointCodecError(f"checkpoint JSON 包含重复键: {key}")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise CheckpointCodecError(f"checkpoint JSON 不允许非有限数值: {value}")


class CheckpointCodec:
    """Encode an allow-listed checkpoint graph without lossy ``default=str`` coercion.

    ``Path`` values are represented relative to ``runtime_root``.  A path outside
    that root is accepted only when ``artifact_id_for_path`` resolves it to a
    persistent artifact id.  On decoding, artifact references remain ids unless
    ``path_for_artifact_id`` is supplied.
    """

    def __init__(
        self,
        runtime_root: str | os.PathLike[str] = "var/runtime",
        *,
        artifact_id_for_path: Callable[[Path], str | None] | None = None,
        path_for_artifact_id: Callable[[str], str | os.PathLike[str] | None] | None = None,
        max_bytes: int = MAX_CHECKPOINT_BYTES,
    ) -> None:
        if max_bytes < 1:
            raise ValueError("max_bytes 必须是正整数")
        self.runtime_root = Path(runtime_root).expanduser().resolve(strict=False)
        self.artifact_id_for_path = artifact_id_for_path
        self.path_for_artifact_id = path_for_artifact_id
        self.max_bytes = int(max_bytes)

    def dumps(self, value: Any) -> str:
        """Serialize and size-check a checkpoint value."""

        encoded = self._encode(value, path="$", active=set())
        document = {"codec_version": CHECKPOINT_CODEC_VERSION, "value": encoded}
        try:
            payload = json.dumps(
                document,
                ensure_ascii=False,
                allow_nan=False,
                separators=(",", ":"),
                sort_keys=True,
            )
        except (TypeError, ValueError) as exc:
            raise CheckpointCodecError(f"checkpoint 无法编码为严格 JSON: {exc}") from exc
        size = len(payload.encode("utf-8"))
        if size > self.max_bytes:
            raise CheckpointTooLargeError(
                f"checkpoint 大小 {size} bytes 超过上限 {self.max_bytes} bytes；"
                "请将大型数据写为 Artifact"
            )
        return payload

    def loads(self, payload: str | bytes | bytearray) -> Any:
        """Decode one size-bounded, versioned checkpoint document."""

        if isinstance(payload, str):
            raw = payload.encode("utf-8")
            text = payload
        elif isinstance(payload, (bytes, bytearray)):
            raw = bytes(payload)
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise CheckpointCodecError("checkpoint 不是有效 UTF-8") from exc
        else:
            raise TypeError("checkpoint payload 必须是 str 或 bytes")
        if len(raw) > self.max_bytes:
            raise CheckpointTooLargeError(
                f"checkpoint 大小 {len(raw)} bytes 超过上限 {self.max_bytes} bytes"
            )
        try:
            document = json.loads(
                text,
                object_pairs_hook=_strict_object,
                parse_constant=_reject_constant,
            )
        except CheckpointCodecError:
            raise
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            raise CheckpointCodecError(f"checkpoint JSON 无效: {exc}") from exc
        if not isinstance(document, dict):
            raise CheckpointCodecError("checkpoint 根节点必须是对象")
        if set(document) != {"codec_version", "value"}:
            raise CheckpointCodecError("checkpoint envelope 字段不合法")
        if document["codec_version"] != CHECKPOINT_CODEC_VERSION:
            raise CheckpointCodecError(
                f"不支持的 checkpoint codec version: {document['codec_version']!r}"
            )
        return self._decode(document["value"], path="$")

    def _encode(self, value: Any, *, path: str, active: set[int]) -> Any:
        if value is None or isinstance(value, (bool, int, str)):
            return value
        if isinstance(value, float):
            if not (float("-inf") < value < float("inf")):
                raise UnsupportedCheckpointValue(f"{path}: 不允许 NaN 或 Infinity")
            return value

        if np is not None:
            if isinstance(value, np.ndarray):
                raise UnsupportedCheckpointValue(
                    f"{path}: 不允许 NumPy ndarray；请将大型数组写为 Artifact"
                )
            if isinstance(value, np.generic):
                return self._encode(value.item(), path=path, active=active)

        if isinstance(value, datetime):
            return {_TYPE_KEY: "datetime", "value": value.isoformat()}
        if isinstance(value, date):
            return {_TYPE_KEY: "date", "value": value.isoformat()}
        if isinstance(value, PurePath):
            return self._encode_path(Path(value), path=path)
        if isinstance(value, BaseMessage):
            try:
                serialized = messages_to_dict([value])[0]
            except Exception as exc:
                raise UnsupportedCheckpointValue(
                    f"{path}: LangChain message 无法序列化: {exc}"
                ) from exc
            return {
                _TYPE_KEY: "langchain_message",
                "value": self._encode(serialized, path=f"{path}.message", active=active),
            }

        if isinstance(value, list):
            identity = id(value)
            if identity in active:
                raise UnsupportedCheckpointValue(f"{path}: checkpoint 包含循环引用")
            active.add(identity)
            try:
                return [
                    self._encode(item, path=f"{path}[{index}]", active=active)
                    for index, item in enumerate(value)
                ]
            finally:
                active.remove(identity)

        if isinstance(value, Mapping):
            identity = id(value)
            if identity in active:
                raise UnsupportedCheckpointValue(f"{path}: checkpoint 包含循环引用")
            active.add(identity)
            try:
                encoded: dict[str, Any] = {}
                for key, item in value.items():
                    if not isinstance(key, str):
                        raise UnsupportedCheckpointValue(
                            f"{path}: checkpoint 对象键必须是字符串，收到 {type(key).__name__}"
                        )
                    encoded[key] = self._encode(
                        item,
                        path=f"{path}.{key}",
                        active=active,
                    )
                # Wrapping every user mapping makes the special-object tags collision-free.
                return {_TYPE_KEY: "mapping", "value": encoded}
            finally:
                active.remove(identity)

        raise UnsupportedCheckpointValue(
            f"{path}: 不支持的 checkpoint 类型 {type(value).__module__}.{type(value).__qualname__}"
        )

    def _encode_path(self, source: Path, *, path: str) -> dict[str, str]:
        resolved = source.expanduser().resolve(strict=False)
        try:
            relative = resolved.relative_to(self.runtime_root)
        except ValueError:
            artifact_id = (
                self.artifact_id_for_path(resolved)
                if self.artifact_id_for_path is not None
                else None
            )
            if not isinstance(artifact_id, str) or not artifact_id.strip():
                raise UnsupportedCheckpointValue(
                    f"{path}: Path 必须位于 runtime 根目录内或解析为 artifact_id: {source}"
                )
            return {_TYPE_KEY: "artifact_id", "value": artifact_id.strip()}
        if relative == Path("."):
            relative_text = "."
        else:
            relative_text = relative.as_posix()
        return {_TYPE_KEY: "runtime_path", "value": relative_text}

    def _decode(self, value: Any, *, path: str) -> Any:
        if value is None or isinstance(value, (bool, int, str)):
            return value
        if isinstance(value, float):
            if not (float("-inf") < value < float("inf")):
                raise CheckpointCodecError(f"{path}: 不允许 NaN 或 Infinity")
            return value
        if isinstance(value, list):
            return [self._decode(item, path=f"{path}[{index}]") for index, item in enumerate(value)]
        if not isinstance(value, dict):
            raise CheckpointCodecError(f"{path}: 非法编码节点 {type(value).__name__}")

        value_type = value.get(_TYPE_KEY)
        if not isinstance(value_type, str) or set(value) != {_TYPE_KEY, "value"}:
            raise CheckpointCodecError(f"{path}: 非法类型标记")
        encoded_value = value["value"]
        if value_type == "mapping":
            if not isinstance(encoded_value, dict):
                raise CheckpointCodecError(f"{path}: mapping value 必须是对象")
            return {
                key: self._decode(item, path=f"{path}.{key}")
                for key, item in encoded_value.items()
            }
        if value_type == "datetime":
            if not isinstance(encoded_value, str):
                raise CheckpointCodecError(f"{path}: datetime value 必须是字符串")
            try:
                return datetime.fromisoformat(encoded_value)
            except ValueError as exc:
                raise CheckpointCodecError(f"{path}: datetime 无效") from exc
        if value_type == "date":
            if not isinstance(encoded_value, str):
                raise CheckpointCodecError(f"{path}: date value 必须是字符串")
            try:
                return date.fromisoformat(encoded_value)
            except ValueError as exc:
                raise CheckpointCodecError(f"{path}: date 无效") from exc
        if value_type == "runtime_path":
            return self._decode_runtime_path(encoded_value, path=path)
        if value_type == "artifact_id":
            if not isinstance(encoded_value, str) or not encoded_value:
                raise CheckpointCodecError(f"{path}: artifact_id 无效")
            if self.path_for_artifact_id is None:
                return encoded_value
            resolved = self.path_for_artifact_id(encoded_value)
            if resolved is None:
                raise CheckpointCodecError(
                    f"{path}: artifact_id 无法解析: {encoded_value}"
                )
            return Path(resolved)
        if value_type == "langchain_message":
            serialized = self._decode(encoded_value, path=f"{path}.message")
            if not isinstance(serialized, dict):
                raise CheckpointCodecError(f"{path}: message payload 必须是对象")
            try:
                return messages_from_dict([serialized])[0]
            except Exception as exc:
                raise CheckpointCodecError(f"{path}: LangChain message 无法恢复: {exc}") from exc
        raise CheckpointCodecError(f"{path}: 未知类型标记 {value_type!r}")

    def _decode_runtime_path(self, value: Any, *, path: str) -> Path:
        if not isinstance(value, str) or not value:
            raise CheckpointCodecError(f"{path}: runtime path 无效")
        relative = Path(value)
        if relative.is_absolute() or relative.drive or any(part == ".." for part in relative.parts):
            raise CheckpointCodecError(f"{path}: runtime path 越界")
        resolved = (self.runtime_root / relative).resolve(strict=False)
        try:
            resolved.relative_to(self.runtime_root)
        except ValueError as exc:
            raise CheckpointCodecError(f"{path}: runtime path 越界") from exc
        return resolved


def dumps_checkpoint(
    value: Any,
    *,
    runtime_root: str | os.PathLike[str] = "var/runtime",
    artifact_id_for_path: Callable[[Path], str | None] | None = None,
    max_bytes: int = MAX_CHECKPOINT_BYTES,
) -> str:
    """Convenience wrapper for one-off checkpoint encoding."""

    return CheckpointCodec(
        runtime_root,
        artifact_id_for_path=artifact_id_for_path,
        max_bytes=max_bytes,
    ).dumps(value)


def loads_checkpoint(
    payload: str | bytes | bytearray,
    *,
    runtime_root: str | os.PathLike[str] = "var/runtime",
    path_for_artifact_id: Callable[[str], str | os.PathLike[str] | None] | None = None,
    max_bytes: int = MAX_CHECKPOINT_BYTES,
) -> Any:
    """Convenience wrapper for one-off checkpoint decoding."""

    return CheckpointCodec(
        runtime_root,
        path_for_artifact_id=path_for_artifact_id,
        max_bytes=max_bytes,
    ).loads(payload)


__all__ = [
    "CHECKPOINT_CODEC_VERSION",
    "CHECKPOINT_STAGES",
    "MAX_CHECKPOINT_BYTES",
    "CheckpointCodec",
    "CheckpointCodecError",
    "CheckpointTooLargeError",
    "UnsupportedCheckpointValue",
    "dumps_checkpoint",
    "loads_checkpoint",
    "validate_checkpoint_stage",
]
