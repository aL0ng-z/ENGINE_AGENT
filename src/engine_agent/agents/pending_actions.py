"""Pure helpers for durable, cross-turn execution confirmations.

The coordinator owns routing.  This module only validates serialisable action
payloads, classifies short confirmation replies, restores orchestration fields,
and extracts narrowly-scoped actions from legacy assistant text.
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
import re
from typing import Any, Literal


PendingReply = Literal["confirm", "reject", "switch", "unclear"]
CfdAcceptanceReply = Literal["structural", "optimize", "cancel", "unclear"]

_TASK_ID = re.compile(
    r"^(?P<task_type>design|evaluate|visualize|optimize|simulate|chat)"
    r"(?:_(?P<ordinal>[2-9]\d*))?$"
)
_CONFIRMATION_FRAME = re.compile(
    r"(?:是否|要不要|是否需要|请确认|可以开始|would you like|"
    r"do you want|shall (?:i|we)|ready to (?:start|run))",
    re.IGNORECASE,
)
_LEGACY_ACTION_SCOPE_BOUNDARY = re.compile(r"[。！？!?\n；;，,]")
_COMPLETED_ACTION_FRAME = re.compile(
    r"(?:(?:已经|已)\s*(?:执行)?\s*完成(?:了)?|完成了|执行完毕|"
    r"\b(?:succeeded|completed)\b)",
    re.IGNORECASE,
)
_SCHEME_PATTERNS = (
    re.compile(r"(?:方案|scheme)\s*#?\s*(\d{1,4})", re.IGNORECASE),
    re.compile(r"第\s*(\d{1,4})\s*(?:个)?方案"),
)


def _clean_text(value: Any, *, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    return cleaned[:limit]


def _normalise_task_id(value: Any) -> tuple[str, str] | None:
    if not isinstance(value, str):
        return None
    candidate = value.strip().lower()
    match = _TASK_ID.fullmatch(candidate)
    if match is None:
        return None
    return candidate, match.group("task_type")


def normalize_pending_action(value: Any) -> dict[str, Any] | None:
    """Return a detached, bounded action or ``None`` for an invalid payload."""

    if not isinstance(value, Mapping) or value.get("kind") != "execute_task_plan":
        return None

    raw_queue = value.get("task_queue")
    if not isinstance(raw_queue, list) or not 1 <= len(raw_queue) <= 20:
        return None

    queue: list[str] = []
    task_types: dict[str, str] = {}
    for raw_task in raw_queue:
        resolved = _normalise_task_id(raw_task)
        if resolved is None:
            return None
        task_id, task_type = resolved
        if task_id in task_types:
            return None
        queue.append(task_id)
        task_types[task_id] = task_type

    raw_contexts = value.get("task_contexts", {})
    raw_subtypes = value.get("task_subtypes", {})
    raw_conditions = value.get("task_conditions", {})
    if not all(
        isinstance(item, Mapping)
        for item in (raw_contexts, raw_subtypes, raw_conditions)
    ):
        return None

    contexts: dict[str, str] = {}
    subtypes: dict[str, str] = {}
    conditions: dict[str, str | None] = {}
    for task_id in queue:
        context = raw_contexts.get(task_id)
        if context is not None:
            cleaned_context = _clean_text(context, limit=4_000)
            if cleaned_context is None:
                return None
            contexts[task_id] = cleaned_context

        subtype = raw_subtypes.get(task_id)
        if subtype is not None:
            cleaned_subtype = _clean_text(subtype, limit=64)
            if cleaned_subtype is None or not re.fullmatch(
                r"[a-z][a-z0-9_-]{0,63}", cleaned_subtype.lower()
            ):
                return None
            subtypes[task_id] = cleaned_subtype.lower()

        condition = raw_conditions.get(task_id)
        if condition is None:
            conditions[task_id] = None
        else:
            cleaned_condition = _clean_text(condition, limit=4_000)
            if cleaned_condition is None:
                return None
            conditions[task_id] = cleaned_condition

    raw_indices = value.get("selected_scheme_indices", [])
    if not isinstance(raw_indices, list):
        return None
    selected: list[int] = []
    for raw_index in raw_indices:
        if (
            isinstance(raw_index, bool)
            or not isinstance(raw_index, int)
            or not 1 <= raw_index <= 9_999
        ):
            return None
        if raw_index not in selected:
            selected.append(raw_index)

    source_turn_id = value.get("source_turn_id")
    if source_turn_id is not None:
        source_turn_id = _clean_text(source_turn_id, limit=256)
        if source_turn_id is None:
            return None

    action: dict[str, Any] = {
        "kind": "execute_task_plan",
        "task_queue": queue,
        "task_contexts": contexts,
        "task_subtypes": subtypes,
        "task_conditions": conditions,
        "selected_scheme_indices": selected,
        "source_turn_id": source_turn_id,
    }
    return action


def normalize_cfd_acceptance_decision(value: Any) -> dict[str, Any] | None:
    """Validate the two durable plans offered after CFD target rejection."""

    if not isinstance(value, Mapping) or value.get("kind") != "cfd_acceptance_decision":
        return None
    structural_action = normalize_pending_action(value.get("structural_action"))
    optimize_action = normalize_pending_action(value.get("optimize_action"))
    question = _clean_text(value.get("question"), limit=12_000)
    if structural_action is None or optimize_action is None or question is None:
        return None

    raw_indices = value.get("scheme_indices")
    if not isinstance(raw_indices, list) or not raw_indices:
        return None
    scheme_indices: list[int] = []
    for raw_index in raw_indices:
        if (
            isinstance(raw_index, bool)
            or not isinstance(raw_index, int)
            or not 1 <= raw_index <= 9_999
        ):
            return None
        if raw_index not in scheme_indices:
            scheme_indices.append(raw_index)

    return {
        "kind": "cfd_acceptance_decision",
        "scheme_indices": scheme_indices,
        "structural_action": structural_action,
        "optimize_action": optimize_action,
        "question": question,
    }


def _reply_key(text: str) -> str:
    return re.sub(r"[\s，。！？、,.!?;；:：\"'“”‘’]+", "", text.strip().lower())


def classify_pending_reply(text: Any) -> PendingReply:
    """Classify a reply without consulting an LLM."""

    if not isinstance(text, str) or not text.strip():
        return "unclear"
    key = _reply_key(text)
    confirm = {
        "请执行",
        "执行",
        "执行吧",
        "开始",
        "开始吧",
        "开始执行",
        "继续",
        "继续吧",
        "继续执行",
        "是",
        "好的",
        "好",
        "可以",
        "确认",
        "确认执行",
        "确认开始",
        "可以启动",
        "可以执行",
        "同意启动",
        "同意执行",
        "yes",
        "ok",
        "okay",
        "proceed",
        "start",
        "continue",
        "goahead",
        "doit",
    }
    reject = {
        "否",
        "不",
        "不执行",
        "不要执行",
        "不用",
        "不用了",
        "取消",
        "算了",
        "停止",
        "no",
        "cancel",
        "stop",
        "donot",
        "dont",
        "never mind",
        "nevermind",
    }
    if key in confirm:
        return "confirm"
    if key in reject:
        return "reject"

    switch_patterns = (
        r"(?:新的|重新|换个|改成).*(?:设计|评估|优化|可视化|仿真)",
        r"(?:帮我|请).*(?:设计|评估|优化|可视化|仿真)",
        r"\b(?:new|instead|switch to|change to)\b.*"
        r"\b(?:design|evaluate|optimi[sz]e|visuali[sz]e|simulat)\w*",
    )
    if any(re.search(pattern, text, re.IGNORECASE) for pattern in switch_patterns):
        return "switch"
    if re.search(
        r"取消|不启动|不要启动|不执行|不要执行|不用启动|无需启动|"
        r"\b(?:cancel|stop|do\s*not\s*(?:start|run)|don't\s*(?:start|run))\b",
        text,
        re.IGNORECASE,
    ):
        return "reject"
    return "unclear"


def classify_cfd_acceptance_reply(text: Any) -> CfdAcceptanceReply:
    """Classify an explicit choice after a CFD design-target check fails."""

    if not isinstance(text, str) or not text.strip():
        return "unclear"
    structural = bool(
        re.search(
            r"(?:继续|仍然|直接|启动|执行|进行|开始)?.*"
            r"(?:结构强度|强度校核|结构校核|应力分析|structural)",
            text,
            re.IGNORECASE,
        )
    )
    optimize = bool(
        re.search(
            r"(?:继续|返回|重新|再次|再|启动|执行|进行)?.*"
            r"(?:优化|optimi[sz])",
            text,
            re.IGNORECASE,
        )
    )
    if structural and optimize:
        return "unclear"
    if structural:
        return "structural"
    if optimize:
        return "optimize"
    if classify_pending_reply(text) == "reject":
        return "cancel"
    return "unclear"


def _selected_schemes(text: str) -> list[int]:
    selected: list[int] = []
    for pattern in _SCHEME_PATTERNS:
        for match in pattern.finditer(text):
            value = int(match.group(1))
            if value not in selected:
                selected.append(value)
    return selected


def _candidate_context(text: str, match_start: int) -> str:
    segments = [
        item.strip()
        for item in re.split(r"(?<=[。！？!?\n；;])", text)
        if item.strip()
    ]
    cursor = 0
    for segment in segments:
        next_cursor = cursor + len(segment)
        if cursor <= match_start <= next_cursor:
            return segment[:500]
        cursor = next_cursor
    return text[-500:].strip()


def _legacy_action_scope(text: str, match_start: int) -> str:
    """Return the punctuation-bounded clause containing one legacy action."""

    start = 0
    for boundary in _LEGACY_ACTION_SCOPE_BOUNDARY.finditer(text, 0, match_start):
        start = boundary.end()
    boundary = _LEGACY_ACTION_SCOPE_BOUNDARY.search(text, match_start)
    end = boundary.start() if boundary is not None else len(text)
    return text[start:end].strip()


def _action_candidate(
    *,
    task_type: str,
    subtype: str | None,
    context: str,
    selected: list[int],
    source_turn_id: str | None,
) -> dict[str, Any]:
    task_id = task_type
    raw = {
        "kind": "execute_task_plan",
        "task_queue": [task_id],
        "task_contexts": {task_id: context},
        "task_subtypes": ({task_id: subtype} if subtype else {}),
        "task_conditions": {},
        "selected_scheme_indices": selected,
        "source_turn_id": source_turn_id,
    }
    action = normalize_pending_action(raw)
    if action is None:  # Defensive: constants above must form a valid action.
        raise RuntimeError("legacy action candidate failed internal validation")
    return action


def infer_legacy_pending_actions(
    assistant_text: Any,
    *,
    source_turn_id: str | None = None,
    require_confirmation: bool = True,
) -> dict[str, Any]:
    """Infer zero, one, or multiple explicit actions from legacy assistant text.

    The result is always ``{"status", "count", "actions"}``.  Callers may
    auto-resume only when ``status == "unique"``.
    """

    if not isinstance(assistant_text, str) or not assistant_text.strip():
        return {"status": "none", "count": 0, "actions": []}
    window = assistant_text.strip()[-1_200:]
    if require_confirmation and _CONFIRMATION_FRAME.search(window) is None:
        return {"status": "none", "count": 0, "actions": []}

    patterns: tuple[tuple[str, str | None, re.Pattern[str]], ...] = (
        (
            "simulate",
            "structural",
            re.compile(
                r"(?:结构强度(?:分析|校核|仿真)?|强度校核|应力分析|structural"
                r"(?:\s+(?:analysis|simulation))?)",
                re.IGNORECASE,
            ),
        ),
        (
            "simulate",
            "cfd",
            re.compile(
                r"(?:cfd|流场仿真|气动仿真|数值流场|flow\s+simulation)",
                re.IGNORECASE,
            ),
        ),
        (
            "optimize",
            None,
            re.compile(
                r"(?:pso|粒子群|(?:执行|启动|进行|run|start)?\s*"
                r"(?:优化|optimi[sz](?:e|ation)))",
                re.IGNORECASE,
            ),
        ),
        (
            "evaluate",
            None,
            re.compile(r"(?:性能评估|重新评估|evaluate|evaluation)", re.IGNORECASE),
        ),
        (
            "visualize",
            None,
            re.compile(r"(?:几何可视化|3d可视化|visuali[sz](?:e|ation))", re.IGNORECASE),
        ),
        (
            "design",
            None,
            re.compile(r"(?:生成设计|叶片设计|generate\s+(?:a\s+)?design)", re.IGNORECASE),
        ),
    )

    candidates: list[dict[str, Any]] = []
    identities: set[tuple[str, str | None]] = set()
    for task_type, subtype, pattern in patterns:
        identity = (task_type, subtype)
        if identity in identities:
            continue
        match = next(
            (
                candidate
                for candidate in pattern.finditer(window)
                if _COMPLETED_ACTION_FRAME.search(
                    _legacy_action_scope(window, candidate.start())
                )
                is None
            ),
            None,
        )
        if match is None:
            continue
        identities.add(identity)
        action_scope = _legacy_action_scope(window, match.start())
        candidates.append(
            _action_candidate(
                task_type=task_type,
                subtype=subtype,
                context=_candidate_context(window, match.start()),
                selected=_selected_schemes(action_scope),
                source_turn_id=source_turn_id,
            )
        )

    count = len(candidates)
    return {
        "status": "none" if count == 0 else "unique" if count == 1 else "ambiguous",
        "count": count,
        "actions": candidates,
    }


def restore_pending_plan(
    state: Mapping[str, Any],
    action: Mapping[str, Any],
) -> dict[str, Any]:
    """Return a new state with a validated pending plan restored for dispatch."""

    normalized = normalize_pending_action(action)
    if normalized is None:
        raise ValueError("pending_action 无效，无法恢复")
    restored = dict(state)
    restored["task_queue"] = list(normalized["task_queue"])
    restored["task_contexts"] = deepcopy(normalized["task_contexts"])
    restored["task_subtypes"] = deepcopy(normalized["task_subtypes"])
    restored["task_conditions"] = deepcopy(normalized["task_conditions"])
    restored["task_mode"] = (
        "sequential" if len(normalized["task_queue"]) > 1 else "single"
    )
    restored["current_task_index"] = 0
    if normalized["selected_scheme_indices"]:
        restored["selected_scheme_indices"] = list(
            normalized["selected_scheme_indices"]
        )
    restored["has_conditional_logic"] = any(
        bool(condition)
        for condition in normalized["task_conditions"].values()
    )
    restored["pending_action"] = None
    restored["waiting_for_user"] = False
    restored["user_question"] = None
    restored["pending_agent"] = None
    restored["pending_interaction"] = None
    restored["final_result"] = None
    restored["error_message"] = None
    restored["next_action"] = None
    restored["target_agent"] = None
    restored["intent_type"] = "continue"
    restored["_task_dispatches"] = []
    return restored


def _action_label(action: Mapping[str, Any], language: str) -> str:
    task_id = action["task_queue"][0]
    task_type = _TASK_ID.fullmatch(task_id).group("task_type")  # type: ignore[union-attr]
    subtype = action["task_subtypes"].get(task_id)
    zh = {
        ("simulate", None): "仿真",
        ("simulate", "cfd"): "CFD仿真",
        ("simulate", "structural"): "结构强度校核",
        ("simulate", "characteristic"): "特性线计算",
        ("optimize", None): "优化",
        ("evaluate", None): "性能评估",
        ("visualize", None): "三维可视化",
        ("design", None): "叶片设计",
        ("chat", None): "对话任务",
    }
    en = {
        ("simulate", None): "simulation",
        ("simulate", "cfd"): "CFD simulation",
        ("simulate", "structural"): "structural verification",
        ("simulate", "characteristic"): "characteristic-line calculation",
        ("optimize", None): "optimization",
        ("evaluate", None): "performance evaluation",
        ("visualize", None): "3D visualization",
        ("design", None): "blade design",
        ("chat", None): "chat task",
    }
    labels = en if language == "en" else zh
    return labels.get((task_type, subtype), labels.get((task_type, None), task_type))


def format_pending_confirmation(
    action: Mapping[str, Any],
    language: str = "zh",
) -> str:
    """Format a bounded confirmation question for a valid pending plan."""

    normalized = normalize_pending_action(action)
    if normalized is None:
        raise ValueError("pending_action 无效，无法生成确认问题")
    labels = [_action_label(
        {
            **normalized,
            "task_queue": [task_id],
        },
        language,
    ) for task_id in normalized["task_queue"]]
    workflow = " → ".join(labels)
    selected = normalized["selected_scheme_indices"]
    if language == "en":
        scheme_note = (
            " for scheme" + ("s " if len(selected) > 1 else " ")
            + ", ".join(str(item) for item in selected)
            if selected
            else ""
        )
        return (
            f"The execution plan is ready: {workflow}{scheme_note}. "
            "No engineering run has started yet. Execute it now? (yes/no)"
        )
    scheme_note = (
        "（方案" + "、".join(str(item) for item in selected) + "）"
        if selected
        else ""
    )
    return (
        f"已准备待执行计划：{workflow}{scheme_note}。"
        "目前尚未创建工程运行，是否现在执行？（是/否）"
    )


__all__ = [
    "CfdAcceptanceReply",
    "PendingReply",
    "classify_cfd_acceptance_reply",
    "classify_pending_reply",
    "format_pending_confirmation",
    "infer_legacy_pending_actions",
    "normalize_cfd_acceptance_decision",
    "normalize_pending_action",
    "restore_pending_plan",
]
