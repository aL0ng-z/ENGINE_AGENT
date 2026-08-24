"""Canonical CFD performance parsing and trusted Artifact resolution."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import math
import os
from pathlib import Path
import re
from typing import Any

from engine_agent.platform.paths import validate_run_id
from engine_agent.platform.run_manager import validate_artifact_id

_REQUIRED_METRICS = ("flow_rate", "efficiency", "pressure_ratio")
_HEADER_ALIASES = {
    "flow": "flow_rate",
    "flowrate": "flow_rate",
    "massflow": "flow_rate",
    "massflowrate": "flow_rate",
    "efficiency": "efficiency",
    "isentropiccompressionefficiency": "efficiency",
    "pressureratio": "pressure_ratio",
    "totalpressureratio": "pressure_ratio",
}
_WHITESPACE_FIELD_RE = re.compile(r"(?:[^\s\[]+)(?:\s*\[[^\]]*\])?")
_API_ARTIFACT_RE = re.compile(r"^/api/artifacts/(?P<artifact_id>a_[0-9a-f]{16})$")
_USABLE_ARTIFACT_STATUSES = frozenset({"published", "ready", "available"})


def _normalise_header(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.strip().lower())


def _split_fields(line: str, *, header: bool) -> list[str]:
    text = line.strip().lstrip("\ufeff")
    if "\t" in text:
        return [field.strip() for field in text.split("\t")]
    if header:
        return text.split()
    return [match.group(0).strip() for match in _WHITESPACE_FIELD_RE.finditer(text)]


def _finite_metric(value: str, *, metric: str) -> float:
    raw = value.strip()
    if "[" in raw:
        raw = raw.split("[", 1)[0].strip()
    try:
        number = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"CFD 性能字段 {metric} 不是有效数值: {value!r}") from exc
    if not math.isfinite(number):
        raise ValueError(f"CFD 性能字段 {metric} 必须为有限数: {value!r}")
    return number


def parse_cfd_performance_lines(
    lines: Sequence[str],
    *,
    require_complete: bool = True,
) -> dict[str, float]:
    """Parse the first non-empty CFX performance row into canonical finite values."""

    content = [str(line).strip() for line in lines if str(line).strip()]
    if len(content) < 2:
        raise ValueError("CFD 性能数据不完整：至少需要表头和一行数据")

    headers = _split_fields(content[0], header=True)
    values = _split_fields(content[1], header=False)
    if len(headers) != len(values):
        raise ValueError(
            "CFD 性能数据不完整：表头与数据列数量不一致 " f"({len(headers)} != {len(values)})"
        )

    parsed: dict[str, float] = {}
    for header, value in zip(headers, values):
        metric = _HEADER_ALIASES.get(_normalise_header(header))
        if metric is None:
            continue
        if metric in parsed:
            raise ValueError(f"CFD 性能数据包含重复字段: {metric}")
        parsed[metric] = _finite_metric(value, metric=metric)

    if require_complete:
        missing = [metric for metric in _REQUIRED_METRICS if metric not in parsed]
        if missing:
            raise ValueError(f"CFD 性能数据缺少字段: {', '.join(missing)}")
    if not parsed:
        raise ValueError("CFD 性能数据未包含可识别字段")
    return parsed


def read_cfd_performance_tsv(
    performance_file: str | os.PathLike[str],
    *,
    require_complete: bool = True,
) -> dict[str, float]:
    """Read one UTF-8 CFX performance export from a trusted local path."""

    path = Path(performance_file)
    with path.open("r", encoding="utf-8") as stream:
        return parse_cfd_performance_lines(
            stream.readlines(),
            require_complete=require_complete,
        )


def _artifact_id_from_reference(reference: str) -> str:
    if not isinstance(reference, str):
        raise ValueError("CFD performance Artifact reference must be a string")
    raw = reference.strip()
    if raw.startswith(("http://", "https://")):
        raise ValueError("HTTP URLs are not trusted CFD performance Artifact references")
    match = _API_ARTIFACT_RE.fullmatch(raw)
    return validate_artifact_id(match.group("artifact_id") if match else raw)


def _performance_artifact_candidates(
    repository: Any,
    *,
    run_id: str,
    artifact_reference: str | None,
) -> list[Mapping[str, Any]]:
    if artifact_reference is not None:
        artifact_id = _artifact_id_from_reference(artifact_reference)
        record = repository.get_artifact(artifact_id)
        return [record] if isinstance(record, Mapping) else []
    records = repository.list_artifacts(run_id=run_id)
    return [
        record
        for record in reversed(records)
        if isinstance(record, Mapping)
        and (
            str(record.get("name") or "").casefold() == "performance.txt"
            or Path(str(record.get("relative_path") or "")).name.casefold() == "performance.txt"
        )
    ]


def resolve_cfd_performance_artifact(
    run_manager: Any,
    *,
    session_id: str,
    run_id: str,
    artifact_reference: str | None = None,
) -> dict[str, float]:
    """Resolve performance only through a same-session, same-run Artifact record.

    ``artifact_reference`` accepts an Artifact ID or the local API URL form.  If
    omitted, the run's registered ``performance.txt`` Artifact is discovered.
    Arbitrary filesystem paths and HTTP URLs are deliberately unsupported.
    """

    safe_run_id = validate_run_id(run_id)
    repository = getattr(run_manager, "repository", None)
    verify = getattr(run_manager, "verify_artifact_record", None)
    if repository is None or not callable(verify):
        raise ValueError("RunManager does not provide trusted Artifact resolution")
    run = repository.get_run(safe_run_id)
    if (
        not isinstance(run, Mapping)
        or run.get("session_id") != session_id
        or str(run.get("kind") or "").lower() != "cfd"
    ):
        raise ValueError("CFD run does not belong to the requested session")

    candidates = _performance_artifact_candidates(
        repository,
        run_id=safe_run_id,
        artifact_reference=artifact_reference,
    )
    for record in candidates:
        if (
            record.get("session_id") != session_id
            or record.get("run_id") != safe_run_id
            or str(record.get("status") or "").lower() not in _USABLE_ARTIFACT_STATUSES
            or bool(record.get("is_directory"))
        ):
            continue
        path = Path(verify(record))
        if path.name.casefold() != "performance.txt" or not path.is_file():
            continue
        return read_cfd_performance_tsv(path)
    raise FileNotFoundError("未找到属于指定 Session/run 的 performance.txt Artifact")


def resolve_latest_cfd_performance_artifact(
    run_manager: Any,
    *,
    session_id: str,
    design_task_id: str,
    scheme_index: int,
    design_version: int,
) -> dict[str, float]:
    """Compatibility lookup for old memory records that do not contain ``run_id``."""

    repository = getattr(run_manager, "repository", None)
    list_runs = getattr(repository, "list_runs", None)
    if callable(list_runs):
        matching = [
            run
            for run in list_runs(
                session_id=session_id,
                design_task_id=design_task_id,
                kind="cfd",
            )
            if str(run.get("status") or "") in {"succeeded", "recovered"}
            and int(run.get("scheme_index") or 0) == int(scheme_index)
            and int(run.get("design_version") or 0) == int(design_version)
        ]
        matching.sort(
            key=lambda run: (
                str(run.get("finished_at") or run.get("updated_at") or run.get("created_at") or ""),
                int(run.get("attempt") or 0),
                str(run.get("run_id") or ""),
            ),
            reverse=True,
        )
        for run in matching:
            try:
                return resolve_cfd_performance_artifact(
                    run_manager,
                    session_id=session_id,
                    run_id=str(run.get("run_id") or ""),
                )
            except FileNotFoundError:
                continue
        if matching:
            raise FileNotFoundError("未找到属于匹配设计身份的 performance.txt Artifact")

    latest = getattr(run_manager, "latest_successful", None)
    if not callable(latest):
        raise ValueError("RunManager does not support successful-run lookup")
    run = latest(
        session_id=session_id,
        design_task_id=design_task_id,
        scheme_index=int(scheme_index),
        design_version=int(design_version),
        kind="cfd",
    )
    if not isinstance(run, Mapping):
        raise FileNotFoundError("未找到匹配设计身份的成功 CFD run")
    return resolve_cfd_performance_artifact(
        run_manager,
        session_id=session_id,
        run_id=str(run.get("run_id") or ""),
    )


__all__ = [
    "parse_cfd_performance_lines",
    "read_cfd_performance_tsv",
    "resolve_cfd_performance_artifact",
    "resolve_latest_cfd_performance_artifact",
]
