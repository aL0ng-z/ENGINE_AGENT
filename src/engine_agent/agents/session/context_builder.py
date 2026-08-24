"""按用途构建有预算、可审计且不会重复当前输入的 Agent 上下文。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from enum import Enum
import json
from types import MappingProxyType
from typing import Any


class ContextPurpose(str, Enum):
    """调用方用途；每种用途拥有独立的对话轮数与字符预算。"""

    PLANNER = "planner"
    CHAT = "chat"
    REWRITE = "rewrite"
    CONDITIONAL_REWRITE = "rewrite"
    DOMAIN_EXPERT = "domain_expert"


class ContextSectionName(str, Enum):
    """文本上下文的固定优先级章节。"""

    EXPLICIT_REFERENCES = "explicit_references"
    ACTIVE_DESIGN = "active_design"
    CURRENT_RUN = "current_run"
    RECENT_CONVERSATION = "recent_conversation"
    OLD_TASKS = "old_tasks"


@dataclass(frozen=True, slots=True)
class ContextPolicy:
    """一种上下文用途的硬限制。

    ``max_turns``/``max_chars`` 保留以兼容既有构造与旧合同；生产路径通过
    ``unbounded`` 标志跳过按轮数与字符的日常裁剪，仅在模型窗口超限时由
    ``ContextCompressionService`` 统一压缩。默认策略面向新行为：
    全部合格历史进入投影，不预先裁剪。
    """

    purpose: ContextPurpose
    max_turns: int
    max_chars: int
    include_conversation: bool = True
    unbounded: bool = False

    def __post_init__(self) -> None:
        if self.max_turns < 0:
            raise ValueError("max_turns 不能为负数")
        if self.max_chars < 0:
            raise ValueError("max_chars 不能为负数")


DEFAULT_CONTEXT_POLICIES: Mapping[ContextPurpose, ContextPolicy] = MappingProxyType(
    {
        ContextPurpose.PLANNER: ContextPolicy(ContextPurpose.PLANNER, 0, 0, unbounded=True),
        ContextPurpose.CHAT: ContextPolicy(ContextPurpose.CHAT, 0, 0, unbounded=True),
        ContextPurpose.REWRITE: ContextPolicy(ContextPurpose.REWRITE, 0, 0, unbounded=True),
        ContextPurpose.DOMAIN_EXPERT: ContextPolicy(
            ContextPurpose.DOMAIN_EXPERT,
            0,
            0,
            include_conversation=False,
            unbounded=True,
        ),
    }
)


@dataclass(frozen=True, slots=True)
class ContextInputs:
    """与存储实现无关的上下文投影输入。

    五个文本章节可以是字符串、映射或序列。映射会按顶层字段拆成完整条目，
    从而允许构建器在不截断字段值的前提下执行预算裁剪。
    ``conversation_history`` 接受 ``role/content/turn_id`` 风格的消息字典。
    Domain Expert 只读取 ``domain_fields``，忽略包括对话在内的其余字段。
    """

    explicit_references: Any = ()
    active_design: Any = ()
    current_run: Any = ()
    conversation_history: Sequence[Mapping[str, Any]] = ()
    old_tasks: Any = ()
    domain_fields: Mapping[str, Any] = field(default_factory=dict)
    current_turn_id: str | None = None
    current_input: str | None = None


@dataclass(frozen=True, slots=True)
class ContextSection:
    """最终纳入 Prompt 的一个完整章节或若干完整条目。"""

    name: ContextSectionName
    title: str
    text: str
    item_count: int
    available_item_count: int
    char_count: int
    truncated: bool


@dataclass(frozen=True, slots=True)
class ContextBuildResult:
    """构建结果；``log_metadata`` 只含计数和章节名，不含实际上下文。"""

    text: str
    sections: tuple[ContextSection, ...]
    char_count: int
    log_metadata: Mapping[str, Any]
    structured_fields: Mapping[str, Any] = field(default_factory=dict)


_SECTION_ORDER = (
    ContextSectionName.EXPLICIT_REFERENCES,
    ContextSectionName.ACTIVE_DESIGN,
    ContextSectionName.CURRENT_RUN,
    ContextSectionName.RECENT_CONVERSATION,
    ContextSectionName.OLD_TASKS,
)

_PLANNER_SECTION_ORDER = (
    ContextSectionName.RECENT_CONVERSATION,
    ContextSectionName.EXPLICIT_REFERENCES,
    ContextSectionName.ACTIVE_DESIGN,
    ContextSectionName.CURRENT_RUN,
    ContextSectionName.OLD_TASKS,
)

_SECTION_TITLES = {
    ContextSectionName.EXPLICIT_REFERENCES: "## 显式引用",
    ContextSectionName.ACTIVE_DESIGN: "## 活动设计",
    ContextSectionName.CURRENT_RUN: "## 当前运行",
    ContextSectionName.RECENT_CONVERSATION: "## 最近对话",
    ContextSectionName.OLD_TASKS: "## 旧任务",
}


@dataclass(frozen=True, slots=True)
class _ConversationProjection:
    items_newest_first: tuple[str, ...]
    available_turns: int
    excluded_messages: int


class ContextBuilder:
    """按固定优先级构建用途化上下文。

    裁剪只发生在章节或条目边界。一旦某个高优先级完整条目无法放入预算，
    构建器就停止，不会绕过它去填充更低优先级内容。
    """

    def __init__(
        self,
        policies: Mapping[ContextPurpose | str, ContextPolicy] | None = None,
    ) -> None:
        configured = dict(DEFAULT_CONTEXT_POLICIES)
        for raw_purpose, policy in (policies or {}).items():
            purpose = self._coerce_purpose(raw_purpose)
            if not isinstance(policy, ContextPolicy):
                raise TypeError("policies 的值必须是 ContextPolicy")
            if policy.purpose is not purpose:
                raise ValueError("ContextPolicy.purpose 与 policies 的键不一致")
            configured[purpose] = policy
        self._policies = MappingProxyType(configured)

    @staticmethod
    def _coerce_purpose(purpose: ContextPurpose | str) -> ContextPurpose:
        try:
            return purpose if isinstance(purpose, ContextPurpose) else ContextPurpose(purpose)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"未知上下文用途: {purpose!r}") from exc

    def policy_for(self, purpose: ContextPurpose | str) -> ContextPolicy:
        """返回用途策略，供调用方在执行前记录安全诊断信息。"""

        return self._policies[self._coerce_purpose(purpose)]

    def build(
        self,
        purpose: ContextPurpose | str,
        inputs: ContextInputs | None = None,
        *,
        explicit_references: Any = None,
        active_design: Any = None,
        current_run: Any = None,
        conversation_history: Sequence[Mapping[str, Any]] | None = None,
        old_tasks: Any = None,
        domain_fields: Mapping[str, Any] | None = None,
        current_turn_id: str | None = None,
        current_input: str | None = None,
    ) -> ContextBuildResult:
        """构建一次上下文。

        调用方可传一个 ``ContextInputs``，也可完全使用关键字参数；两种形式不能
        混用，以免持久层投影被局部覆盖后产生难以察觉的不一致。
        """

        purpose = self._coerce_purpose(purpose)
        supplied_overrides = (
            explicit_references,
            active_design,
            current_run,
            conversation_history,
            old_tasks,
            domain_fields,
            current_turn_id,
            current_input,
        )
        if inputs is not None and any(value is not None for value in supplied_overrides):
            raise ValueError("传入 ContextInputs 时不能再提供单独的上下文字段")
        if inputs is None:
            inputs = ContextInputs(
                explicit_references=(() if explicit_references is None else explicit_references),
                active_design=() if active_design is None else active_design,
                current_run=() if current_run is None else current_run,
                conversation_history=(() if conversation_history is None else conversation_history),
                old_tasks=() if old_tasks is None else old_tasks,
                domain_fields={} if domain_fields is None else domain_fields,
                current_turn_id=current_turn_id,
                current_input=current_input,
            )
        elif not isinstance(inputs, ContextInputs):
            raise TypeError("inputs 必须是 ContextInputs")

        policy = self.policy_for(purpose)
        if purpose is ContextPurpose.DOMAIN_EXPERT:
            return self._build_domain_result(policy, inputs)
        return self._build_text_result(policy, inputs)

    def build_for_planner(self, inputs: ContextInputs) -> ContextBuildResult:
        return self.build(ContextPurpose.PLANNER, inputs)

    def build_for_chat(self, inputs: ContextInputs) -> ContextBuildResult:
        return self.build(ContextPurpose.CHAT, inputs)

    def build_for_rewrite(self, inputs: ContextInputs) -> ContextBuildResult:
        return self.build(ContextPurpose.REWRITE, inputs)

    def build_for_domain(
        self,
        fields: Mapping[str, Any],
    ) -> ContextBuildResult:
        return self.build(
            ContextPurpose.DOMAIN_EXPERT,
            ContextInputs(domain_fields=fields),
        )

    @staticmethod
    def _build_domain_result(
        policy: ContextPolicy,
        inputs: ContextInputs,
    ) -> ContextBuildResult:
        if not isinstance(inputs.domain_fields, Mapping):
            raise TypeError("domain_fields 必须是映射")
        fields = deepcopy(dict(inputs.domain_fields))
        metadata = {
            "purpose": policy.purpose.value,
            "budget_chars": policy.max_chars,
            "max_turns": policy.max_turns,
            "char_count": 0,
            "included_sections": (),
            "section_stats": (),
            "domain_field_count": len(fields),
            "conversation_included": False,
            "excluded_current_turn_messages": 0,
        }
        return ContextBuildResult(
            text="",
            sections=(),
            char_count=0,
            log_metadata=metadata,
            structured_fields=fields,
        )

    def _build_text_result(
        self,
        policy: ContextPolicy,
        inputs: ContextInputs,
    ) -> ContextBuildResult:
        conversation = self._project_conversation(
            inputs.conversation_history,
            current_turn_id=inputs.current_turn_id,
            current_input=inputs.current_input,
            max_turns=policy.max_turns if policy.include_conversation else 0,
            unbounded=policy.unbounded,
        )
        available_items = {
            ContextSectionName.EXPLICIT_REFERENCES: self._normalise_items(
                inputs.explicit_references
            ),
            ContextSectionName.ACTIVE_DESIGN: self._normalise_items(inputs.active_design),
            ContextSectionName.CURRENT_RUN: self._normalise_items(inputs.current_run),
            ContextSectionName.RECENT_CONVERSATION: conversation.items_newest_first,
            ContextSectionName.OLD_TASKS: self._normalise_items(inputs.old_tasks),
        }

        blocks: list[str] = []
        built_sections: list[ContextSection] = []
        stats: dict[ContextSectionName, dict[str, Any]] = {}
        budget_exhausted = False

        section_order = (
            _PLANNER_SECTION_ORDER
            if policy.purpose is ContextPurpose.PLANNER
            else _SECTION_ORDER
        )

        for name in section_order:
            candidates = available_items[name]
            selected_priority_order: list[str] = []
            section_truncated = False

            if not budget_exhausted:
                for item in candidates:
                    proposed = [*selected_priority_order, item]
                    display_items = (
                        list(reversed(proposed))
                        if name is ContextSectionName.RECENT_CONVERSATION
                        else proposed
                    )
                    proposed_block = self._render_section(name, display_items)
                    proposed_text = "\n\n".join([*blocks, proposed_block])
                    if policy.unbounded or len(proposed_text) <= policy.max_chars:
                        selected_priority_order.append(item)
                        continue
                    section_truncated = True
                    budget_exhausted = True
                    break

            if budget_exhausted and not selected_priority_order and candidates:
                section_truncated = True

            if selected_priority_order:
                display_items = (
                    list(reversed(selected_priority_order))
                    if name is ContextSectionName.RECENT_CONVERSATION
                    else selected_priority_order
                )
                block = self._render_section(name, display_items)
                blocks.append(block)
                built_sections.append(
                    ContextSection(
                        name=name,
                        title=_SECTION_TITLES[name],
                        text=block,
                        item_count=len(selected_priority_order),
                        available_item_count=len(candidates),
                        char_count=len(block),
                        truncated=section_truncated
                        or len(selected_priority_order) < len(candidates),
                    )
                )

            stats[name] = {
                "name": name.value,
                "available_items": len(candidates),
                "included_items": len(selected_priority_order),
                "char_count": (
                    built_sections[-1].char_count
                    if built_sections and built_sections[-1].name is name
                    else 0
                ),
                "truncated": bool(candidates)
                and (section_truncated or len(selected_priority_order) < len(candidates)),
            }

        text = "\n\n".join(blocks)
        metadata = {
            "purpose": policy.purpose.value,
            "budget_chars": policy.max_chars,
            "max_turns": policy.max_turns,
            "char_count": len(text),
            "included_sections": tuple(section.name.value for section in built_sections),
            "section_stats": tuple(stats[name] for name in section_order),
            "domain_field_count": 0,
            "conversation_included": any(
                section.name is ContextSectionName.RECENT_CONVERSATION for section in built_sections
            ),
            "conversation_turns_available": conversation.available_turns,
            "excluded_current_turn_messages": conversation.excluded_messages,
        }
        return ContextBuildResult(
            text=text,
            sections=tuple(built_sections),
            char_count=len(text),
            log_metadata=metadata,
            structured_fields={},
        )

    @staticmethod
    def _strict_json(value: Any) -> str:
        try:
            return json.dumps(
                value,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        except (TypeError, ValueError) as exc:
            raise TypeError(f"上下文条目不是可序列化的基本类型: {type(value).__name__}") from exc

    @classmethod
    def _normalise_items(cls, value: Any) -> tuple[str, ...]:
        if value is None:
            return ()
        if isinstance(value, str):
            stripped = value.strip()
            return (stripped,) if stripped else ()
        if isinstance(value, Mapping):
            items = []
            for key, item in value.items():
                if not isinstance(key, str):
                    raise TypeError("上下文章节映射的键必须是字符串")
                items.append(f"{key}: {cls._strict_json(item)}")
            return tuple(items)
        if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
            items = []
            for item in value:
                if isinstance(item, str):
                    rendered = item.strip()
                else:
                    rendered = cls._strict_json(item)
                if rendered:
                    items.append(rendered)
            return tuple(items)
        return (cls._strict_json(value),)

    @staticmethod
    def _render_section(name: ContextSectionName, items: Sequence[str]) -> str:
        rendered_items = []
        for item in items:
            indented = item.replace("\n", "\n  ")
            rendered_items.append(f"- {indented}")
        return f"{_SECTION_TITLES[name]}\n" + "\n".join(rendered_items)

    @classmethod
    def _project_conversation(
        cls,
        history: Sequence[Mapping[str, Any]],
        *,
        current_turn_id: str | None,
        current_input: str | None,
        max_turns: int,
        unbounded: bool = False,
    ) -> _ConversationProjection:
        if isinstance(history, (str, bytes, bytearray)) or not isinstance(history, Sequence):
            raise TypeError("conversation_history 必须是消息序列")

        turns: list[list[Mapping[str, Any]]] = []
        turn_indexes: dict[str, int] = {}
        excluded_messages = 0
        last_turn_index: int | None = None
        in_current_turn = False

        for message in history:
            if not isinstance(message, Mapping):
                raise TypeError("conversation_history 的消息必须是映射")
            role = message.get("role")
            is_rolling_summary = role == "system" and message.get("event_type") == "rolling_summary"
            if role not in {"user", "assistant"} and not is_rolling_summary:
                continue
            raw_turn_id = message.get("turn_id")
            turn_id = str(raw_turn_id) if raw_turn_id is not None else None
            if current_turn_id is not None and turn_id == current_turn_id:
                excluded_messages += 1
                in_current_turn = True
                continue
            if turn_id is not None:
                # 离开当前轮后，未标记消息不再按当前轮防御性排除。
                in_current_turn = False

            # 对旧数据防御：遇到已标记的当前 user 后，连续未标记的
            # assistant 消息也按当前轮排除，避免中间 Agent 结果进入投影。
            if (
                current_turn_id is not None
                and in_current_turn
                and turn_id is None
                and role == "assistant"
            ):
                excluded_messages += 1
                continue

            if turn_id is not None:
                if turn_id not in turn_indexes:
                    turn_indexes[turn_id] = len(turns)
                    turns.append([])
                last_turn_index = turn_indexes[turn_id]
            elif role == "user" or last_turn_index is None:
                last_turn_index = len(turns)
                turns.append([])
            turns[last_turn_index].append(message)

        # 兼容尚未写入 turn_id 的旧内存：只排除最后一个尚无助手回复、且内容
        # 等于当前输入的未完成回合，避免误删用户历史中合法重复的问题。
        if current_input is not None and turns:
            last_turn = turns[-1]
            has_assistant = any(message.get("role") == "assistant" for message in last_turn)
            matching_user = any(
                message.get("role") == "user" and message.get("content") == current_input
                for message in last_turn
            )
            if matching_user and not has_assistant:
                excluded_messages += len(last_turn)
                turns.pop()

        available_turns = len(turns)
        selected_turns = turns if unbounded else (turns[-max_turns:] if max_turns else [])
        rendered_turns = []
        for turn in reversed(selected_turns):
            lines = []
            for message in turn:
                content = message.get("content", "")
                rendered = content if isinstance(content, str) else cls._strict_json(content)
                if message.get("event_type") == "rolling_summary":
                    label = "较早对话摘要"
                else:
                    label = "用户" if message.get("role") == "user" else "助手"
                lines.append(f"{label}: {rendered}")
            if lines:
                rendered_turns.append("\n".join(lines))

        return _ConversationProjection(
            items_newest_first=tuple(rendered_turns),
            available_turns=available_turns,
            excluded_messages=excluded_messages,
        )


__all__ = [
    "ContextBuildResult",
    "ContextBuilder",
    "ContextInputs",
    "ContextPolicy",
    "ContextPurpose",
    "ContextSection",
    "ContextSectionName",
    "DEFAULT_CONTEXT_POLICIES",
]
