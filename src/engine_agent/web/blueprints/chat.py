'''Durable chat-turn lifecycle and memory projections.'''

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from datetime import datetime, timezone
import json
import traceback
from uuid import uuid4

from flask import Blueprint, jsonify, request
from langchain_core.messages import HumanMessage

from engine_agent.agents.session import use_session_registry, validate_session_id
from engine_agent.agents.session._utils import ensure_message_id as _ensure_message_id
from engine_agent.agents.session.revision import RevisionTracker
from engine_agent.agents.session.runner import (
    WorkflowExecutionError,
    run_multi_agent_workflow,
)
from engine_agent.agents.pending_actions import (
    normalize_cfd_acceptance_decision,
    normalize_pending_action,
)
from engine_agent.agents.component_expert import resolve_component_intent
from engine_agent.agents.session.workspace import (
    COMPONENT_IDS,
    attach_component_workspace,
    select_component_workspace,
)
from engine_agent.agents.state import (
    AgentNames,
    GRAPH_RECURSION_LIMIT,
    MultiAgentState,
    normalize_planning_mode,
)
from engine_agent.agents.tool_execution import new_execution_id
from engine_agent.web.services import get_web_services
from engine_agent.platform.public_payload import (
    public_artifact_url_or_none as _public_artifact_url_or_none,
    sanitize_public_payload as _sanitize_public_payload,
    sanitize_public_text,
)

from ._shared import system_busy_response

blueprint = Blueprint('engine_agent_chat', __name__)
_COMPONENT_IDS = COMPONENT_IDS


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _new_turn_id() -> str:
    return f'turn_{uuid4().hex[:16]}'


def _log_assistant_response_persisted(
    *,
    turn_id: str,
    assistant_message: object,
    workflow_status: str,
) -> None:
    if isinstance(assistant_message, str):
        text = assistant_message
    else:
        try:
            text = json.dumps(assistant_message, ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError):
            text = str(type(assistant_message).__name__)
    safe_text = sanitize_public_text(text) or ''
    payload = {
        'event': 'assistant_response_persisted',
        'persisted': True,
        'preview': ' '.join(safe_text.split())[:160],
        'response_length': len(safe_text),
        'turn_id': turn_id,
        'workflow_status': workflow_status,
    }
    print('[EngineAgentEvent] ' + json.dumps(payload, ensure_ascii=False, sort_keys=True))


def _initial_state(
    user_message: str,
    language: str,
    previous_state: MultiAgentState | None,
    *,
    component_id: str = 'compressor',
    workspace_component_id: str | None = None,
    session_id: str,
    turn_id: str,
    execution_id: str,
    planning_mode: str | None = None,
    full_access_mode: bool = False,
) -> MultiAgentState:
    previous, component_workspaces = select_component_workspace(
        previous_state, component_id
    )
    inherited_planning_mode = (
        previous_state.get('planning_mode')
        if isinstance(previous_state, Mapping)
        else None
    )
    return {
        'session_id': session_id,
        'turn_id': turn_id,
        'execution_id': execution_id,
        'component_id': component_id,
        'workspace_component_id': workspace_component_id or component_id,
        'component_workspaces': component_workspaces,
        'component_state': deepcopy(previous.get('component_state')),
        'user_input': user_message,
        'messages': [HumanMessage(content=user_message)],
        'language': language,
        'planning_mode': normalize_planning_mode(
            planning_mode if planning_mode is not None else inherited_planning_mode
        ),
        'full_access_mode': bool(full_access_mode),
        'waiting_for_user': False,
        'user_question': None,
        'pending_agent': None,
        'pending_interaction': None,
        'current_agent': AgentNames.COORDINATOR,
        'target_agent': None,
        'agent_messages': [],
        'intent': 'unknown',
        'performance_targets': deepcopy(previous.get('performance_targets') or {}),
        'design_params': deepcopy(previous.get('design_params')),
        'active_design_ref': deepcopy(previous.get('active_design_ref')),
        'selected_scheme_indices': deepcopy(
            previous.get('selected_scheme_indices', [])
        ),
        'performance_by_scheme': deepcopy(previous.get('performance_by_scheme', {})),
        'partial_blade_params': {},
        'evaluation_results': deepcopy(previous.get('evaluation_results')),
        'visualization_path': None,
        'visualization_json_path': None,
        'optimization_history': [],
        'optimization_result': deepcopy(previous.get('optimization_result')),
        'iteration_count': 0,
        'max_iterations': 5,
        'collaboration_log': [],
        'error_message': None,
        'next_action': None,
        'final_result': None,
        'task_mode': 'single',
        'task_queue': [],
        'task_contexts': {},
        'task_subtypes': {},
        'task_conditions': {},
        'has_conditional_logic': False,
        'current_task_index': 0,
        'task_results': deepcopy(previous.get('task_results', {})),
        'last_task': previous.get('last_task'),
        'last_task_time': previous.get('last_task_time'),
        'intent_type': 'new',
        'use_existing_result': None,
        'awaiting_confirmation': False,
        'accumulated_results': [],
        'pending_action': normalize_pending_action(previous.get('pending_action')),
        'pending_cfd_acceptance': normalize_cfd_acceptance_decision(
            previous.get('pending_cfd_acceptance')
        ),
        'cfd_acceptance_by_scheme': deepcopy(
            previous.get('cfd_acceptance_by_scheme', {})
        ),
        'run_id': None,
        '_task_dispatches': [],
        '_task_decisions': [],
        '_turn_run_ids': [],
        '_is_followup_response': False,
        '_followup_agent': None,
        '_sweep_context': None,
        '_sim_followup_context': None,
        'simulation_scheme_index': None,
        'simulation_target_task': None,
        'simulation_task_plan': None,
        'simulation_current_step': None,
        'simulation_status': None,
        'simulation_solve_in_progress': False,
        'simulation_stop_requested': False,
        'simulation_web_monitor_port': None,
    }


def _accepted_state(
    user_message: str,
    language: str,
    previous_state: MultiAgentState | None,
    *,
    component_id: str = 'compressor',
    workspace_component_id: str | None = None,
    session_id: str,
    turn_id: str,
    execution_id: str,
    checkpoint_stage: str | None = None,
    planning_mode: str | None = None,
    full_access_mode: bool = False,
) -> MultiAgentState:
    previous_workspace, component_workspaces = select_component_workspace(
        previous_state, component_id
    )
    previous_active_component = (
        str(previous_state.get('component_id') or 'compressor')
        if isinstance(previous_state, Mapping)
        else None
    )
    cross_component_waiting = previous_active_component != component_id and (
        previous_workspace.get('pending_agent')
        or previous_workspace.get('pending_interaction')
        or (
            isinstance(previous_workspace.get('component_state'), Mapping)
            and previous_workspace['component_state'].get(
                'pending_simulation_confirmation'
            )
        )
    )
    if (
        previous_workspace.get('waiting_for_user')
        and (
            checkpoint_stage == 'waiting'
            or cross_component_waiting
        )
    ):
        state = _initial_state(
            user_message,
            language,
            previous_state,
            component_id=component_id,
            workspace_component_id=workspace_component_id,
            session_id=session_id,
            turn_id=turn_id,
            execution_id=execution_id,
            planning_mode=planning_mode,
            full_access_mode=full_access_mode,
        )
        state.update(deepcopy(previous_workspace))
        state['messages'] = [HumanMessage(content=user_message)]
        state['waiting_for_user'] = False
        state['user_question'] = None
        state['user_input'] = user_message
        state['language'] = language
        state['planning_mode'] = normalize_planning_mode(
            planning_mode
            if planning_mode is not None
            else state.get('planning_mode')
        )
        state['full_access_mode'] = bool(full_access_mode)
        state['session_id'] = session_id
        state['turn_id'] = turn_id
        state['execution_id'] = execution_id
        state['component_id'] = component_id
        state['workspace_component_id'] = workspace_component_id or component_id
        state['component_workspaces'] = component_workspaces
        state['current_agent'] = AgentNames.COORDINATOR
        state['target_agent'] = None
        state['next_action'] = None
        state['final_result'] = None
        state['error_message'] = None
        state['run_id'] = None
        state['collaboration_log'] = []
        state['agent_messages'] = []
        state['_task_dispatches'] = []
        state['_task_decisions'] = []
        state['_turn_run_ids'] = []
        state['pending_action'] = normalize_pending_action(state.get('pending_action'))
        state['pending_cfd_acceptance'] = normalize_cfd_acceptance_decision(
            state.get('pending_cfd_acceptance')
        )
        # waiting 恢复时校验 checkpoint.stage == "waiting" 且 waiting_for_user=True；
        # 从旧字段推导结构化交互，旧会话无须迁移。
        if not isinstance(state.get('pending_interaction'), dict):
            pending_agent = state.get('pending_agent')
            if pending_agent:
                state['pending_interaction'] = {
                    'kind': 'expert_followup',
                    'agent': pending_agent,
                    'question': previous_workspace.get('user_question'),
                    'source_turn_id': previous_workspace.get('turn_id'),
                }
        return state
    return _initial_state(
        user_message,
        language,
        previous_state,
        component_id=component_id,
        workspace_component_id=workspace_component_id,
        session_id=session_id,
        turn_id=turn_id,
        execution_id=execution_id,
        planning_mode=planning_mode,
        full_access_mode=full_access_mode,
    )


def _display_history(memory) -> list[dict]:
    records: list[dict] = []
    pending: dict | None = None
    for message in memory.snapshot().get('conversation_history', []):
        role = message.get('role')
        if role == 'user':
            pending = {
                'user_message': message.get('content', ''),
                'timestamp': message.get('timestamp', ''),
                'turn_id': message.get('turn_id'),
                'type': 'response',
            }
            records.append(pending)
        elif role == 'assistant':
            target = pending
            message_turn = message.get('turn_id')
            if message_turn:
                target = next(
                    (item for item in reversed(records) if item.get('turn_id') == message_turn),
                    target,
                )
            if target is None or 'assistant_response' in target:
                target = {
                    'timestamp': message.get('timestamp', ''),
                    'turn_id': message_turn,
                    'type': 'response',
                }
                records.append(target)
            target['assistant_response'] = message.get('content', '')
            if not target.get('timestamp'):
                target['timestamp'] = message.get('timestamp', '')
    return records


def _stamp_new_messages(memory, start_index: int, turn_id: str) -> None:
    """Compatibility-only stamping of the current turn's ``message_id``.

    Same-turn user input is made idempotent by its stable turn identity, so a
    workflow that re-adds the current user message does not duplicate it.
    Assistant and system messages are never content-deduped, so different tasks
    producing identical text both keep their records.
    """

    with memory._lock:
        seen_user_turns: set[str] = set()
        current: list[dict] = []
        for message in memory.conversation_history[start_index:]:
            if isinstance(message, dict):
                message.setdefault('turn_id', turn_id)
                _ensure_message_id(message)
                if message.get('role') == 'user':
                    stable_turn = str(message.get('turn_id') or '')
                    if stable_turn in seen_user_turns:
                        continue
                    seen_user_turns.add(stable_turn)
            current.append(message)
        memory.conversation_history[start_index:] = current


def _build_checkpoint_callback(
    repository,
    *,
    session_id: str,
    turn_id: str,
    execution_id: str,
    revision_tracker=None,
):
    """Build a bounded writer that cannot target another request or stale turn.

    ``revision_tracker`` serializes the checkpoint revision for one request and
    rejects stale writes.  ``expected_revision`` is threaded through every
    accepted/tool/waiting/terminal write so a downstream failure can never
    overwrite a newer accepted snapshot.
    """

    def persist(
        stage: str,
        state: Mapping[str, object],
        summary: Mapping[str, str],
    ) -> None:
        if stage not in {'planned', 'before_tool', 'after_tool'}:
            raise ValueError('unsupported request checkpoint stage')
        if not isinstance(state, Mapping):
            raise TypeError('checkpoint state must be a mapping')
        if (
            state.get('session_id') != session_id
            or state.get('turn_id') != turn_id
            or state.get('execution_id') != execution_id
        ):
            raise RuntimeError('checkpoint state identity does not match the active request')
        turn = repository.get_turn(turn_id)
        if (
            turn is None
            or turn.get('session_id') != session_id
            or turn.get('status') != 'running'
        ):
            raise RuntimeError('checkpoint target is not the active request turn')

        safe_summary = {}
        for key in ('tool', 'status', 'error'):
            value = summary.get(key)
            if value is None:
                continue
            if not isinstance(value, str):
                raise TypeError('checkpoint summary values must be strings')
            safe_summary[key] = value[:256]

        checkpoint_state = dict(state)
        checkpoint_state.pop('_tool_checkpoint', None)
        checkpoint_state['_tool_checkpoint'] = safe_summary
        expected = revision_tracker.expected() if revision_tracker is not None else None
        saved_revision = repository.save_checkpoint(
            session_id,
            checkpoint_state,
            stage,
            expected_revision=expected,
        )
        if revision_tracker is not None:
            _advance_checkpoint_revision(
                revision_tracker,
                expected=expected,
                saved_revision=saved_revision,
            )

    return persist


def _advance_checkpoint_revision(
    revision_tracker: RevisionTracker,
    *,
    expected: int | None,
    saved_revision: int,
) -> None:
    """Advance the request tracker to the revision committed by the repository."""

    tracked_revision = revision_tracker.advance(expected)
    if tracked_revision != saved_revision:
        raise RuntimeError(
            'checkpoint revision 与请求 tracker 不一致: '
            f'数据库 {saved_revision}，tracker {tracked_revision}'
        )


@blueprint.route('/api/chat', methods=['POST'])
@blueprint.route('/api/chat/stream', methods=['POST'])
def chat():
    services = get_web_services()
    workflow = services.runtime_config.workflow
    if not workflow:
        return jsonify({'error': '请先配置API设置'}), 503
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'error': '请求体必须是 JSON 对象'}), 400
    user_message = data.get('message')
    try:
        session_id = validate_session_id(data.get('session_id', 'default'))
        raw_turn_id = data.get('turn_id')
        turn_id = validate_session_id(raw_turn_id) if raw_turn_id is not None else _new_turn_id()
    except ValueError as exc:
        return jsonify({'error': sanitize_public_text(str(exc))}), 400
    language = data.get('language', 'zh')
    raw_planning_mode = data.get('planning_mode')
    try:
        planning_mode = (
            normalize_planning_mode(raw_planning_mode)
            if raw_planning_mode is not None
            else None
        )
    except ValueError as exc:
        return jsonify({'error': sanitize_public_text(str(exc))}), 400
    raw_full_access_mode = data.get('full_access_mode')
    if raw_full_access_mode is not None and not isinstance(raw_full_access_mode, bool):
        return jsonify({'error': 'full_access_mode 必须是布尔值'}), 400
    workspace_component_id = str(
        data.get('component_id', 'compressor')
    ).strip().lower()
    component_id = workspace_component_id
    if not isinstance(user_message, str) or not user_message.strip():
        return jsonify({'error': '请输入有效的问题'}), 400
    if len(user_message) > services.max_user_message_chars:
        return jsonify({'error': f'消息长度不能超过 {services.max_user_message_chars} 个字符'}), 413
    if language not in {'zh', 'en'}:
        return jsonify({'error': 'language 只能是 zh 或 en'}), 400
    if workspace_component_id not in _COMPONENT_IDS:
        return jsonify(
            {'error': 'component_id 必须是 compressor、performance、turbine 或 combustion'}
        ), 400
    if not services.state.begin_exclusive(session_id):
        return system_busy_response()

    registry = services.container.session_registry
    repository = services.container.session_repository
    memory_token = None
    workflow_state: MultiAgentState | None = None
    memory = None
    history_start = 0
    execution_id = new_execution_id('agent')
    revision_tracker = RevisionTracker()
    try:
        memory_token = registry.activate(session_id)
        memory = registry.get(session_id)
        full_access_mode = (
            bool(memory.current_state.get('full_access_mode', False))
            if raw_full_access_mode is None
            else raw_full_access_mode
        )
        existing_turn = repository.get_turn(turn_id)
        if existing_turn is not None:
            return jsonify(
                {
                    'error': 'turn_id 已存在，请为新请求使用新的 turn_id',
                    'type': 'conflict',
                    'turn_id': turn_id,
                }
            ), 409
        history_start = len(memory.conversation_history)
        checkpoint = repository.get_checkpoint(session_id)
        revision_tracker = RevisionTracker(
            int(checkpoint['revision']) if checkpoint is not None else 0
        )
        cached = services.state.get_or_create_state(session_id).get('state')
        previous_state = (
            checkpoint.get('state')
            if checkpoint is not None
            else cached
        )
        previous_component_id = (
            str(previous_state.get('component_id') or 'compressor')
            if isinstance(previous_state, Mapping)
            else str(memory.current_state.get('component_id') or 'compressor')
        )
        component_id = resolve_component_intent(
            user_message,
            workspace_component_id=workspace_component_id,
            previous_component_id=previous_component_id,
            previous_state=previous_state,
        )
        workflow_state = _accepted_state(
            user_message,
            language,
            previous_state,
            component_id=component_id,
            workspace_component_id=workspace_component_id,
            session_id=session_id,
            turn_id=turn_id,
            execution_id=execution_id,
            planning_mode=planning_mode,
            full_access_mode=full_access_mode,
            checkpoint_stage=(
                str(checkpoint.get('stage')) if checkpoint is not None else None
            ),
        )
        memory_before_acceptance = memory.snapshot()
        memory.current_state['full_access_mode'] = full_access_mode
        memory.add_user_message(user_message, turn_id=turn_id)
        try:
            accepted_expected = revision_tracker.expected()
            with repository.unit_of_work() as uow:
                uow.save_memory(session_id, memory)
                uow.begin_turn(session_id, turn_id, status='accepted')
                accepted_revision = uow.save_checkpoint(
                    session_id,
                    workflow_state,
                    'accepted',
                    expected_revision=accepted_expected,
                )
            _advance_checkpoint_revision(
                revision_tracker,
                expected=accepted_expected,
                saved_revision=accepted_revision,
            )
        except Exception:
            registry.set(type(memory).from_dict(memory_before_acceptance), session_id)
            memory = None
            workflow_state = None
            raise

        services.progress.discard_inactive_turns(session_id, keep_turn_id=turn_id)
        services.progress.clear(session_id, turn_id=turn_id)
        services.progress.publish(
            session_id,
            {
                'type': 'progress',
                'stage': 'init',
                'progress': 1,
                'message': '开始处理请求...',
                'component_id': component_id,
            },
            turn_id=turn_id,
        )
        presentation_factory = getattr(services.callbacks, 'presentation_sink', None)
        presentation_sink = (
            presentation_factory(session_id, turn_id)
            if presentation_factory is not None
            else None
        )
        execution_metadata = {
            'settings': services.runtime_config.settings,
            'checkpoint_callback': _build_checkpoint_callback(
                repository,
                session_id=session_id,
                turn_id=turn_id,
                execution_id=execution_id,
                revision_tracker=revision_tracker,
            ),
        }
        if presentation_sink is not None:
            execution_metadata['presentation_sink'] = presentation_sink

        repository.update_turn(turn_id, status='running')

        def _persist_node_snapshot() -> None:
            """持久化最近成功节点的 Memory 快照（含当前轮未完成写入）。"""
            _stamp_new_messages(memory, history_start, turn_id)
            with repository.unit_of_work() as uow:
                uow.save_memory(session_id, memory)

        with (
            use_session_registry(registry),
            services.callbacks.bind(session_id, turn_id),
            services.container.agent_execution_scope(
                session_id=session_id,
                execution_id=execution_id,
                turn_id=turn_id,
                progress_sink=services.progress.execution_sink(session_id, turn_id),
                metadata=execution_metadata,
            ),
        ):
            run_result = run_multi_agent_workflow(
                workflow,
                workflow_state,
                memory=memory,
                persist_memory=_persist_node_snapshot,
                recursion_limit=GRAPH_RECURSION_LIMIT,
                revision_tracker=revision_tracker,
            )
        if run_result.failed:
            # 节点异常：恢复到最近成功节点的 state 与 Memory 快照。
            recovery_state = run_result.recovery_state
            if recovery_state is not None:
                workflow_state = deepcopy(dict(recovery_state))
                services.state.get_or_create_state(session_id)['state'] = deepcopy(
                    workflow_state
                )
                if run_result.recovery_memory is not None:
                    memory = type(memory).from_dict(run_result.recovery_memory)
                    registry.set(memory, session_id)
            raise run_result.error if run_result.error is not None else WorkflowExecutionError(
                f"工作流在节点 {run_result.node_count + 1} 执行失败"
            )

        final_state = attach_component_workspace(dict(run_result.state))
        workflow_state = final_state
        services.state.get_or_create_state(session_id)['state'] = dict(final_state)
        _stamp_new_messages(memory, history_start, turn_id)
        for item in final_state.get('_component_intermediate_results') or []:
            if not isinstance(item, Mapping):
                continue
            intermediate_message = item.get('result')
            if not isinstance(intermediate_message, str) or not intermediate_message.strip():
                continue
            if any(
                history_item.get('role') == 'assistant'
                and history_item.get('content') == intermediate_message
                and history_item.get('turn_id') == turn_id
                for history_item in memory.conversation_history[history_start:]
            ):
                continue
            memory.add_assistant_message(intermediate_message, turn_id=turn_id)
        if final_state.get('design_params'):
            memory.current_state['design_params'] = final_state['design_params']
        memory.current_state['component_id'] = final_state.get(
            'component_id', component_id
        )
        memory.current_state['planning_mode'] = final_state.get(
            'planning_mode', planning_mode
        )
        memory.current_state['full_access_mode'] = bool(
            final_state.get('full_access_mode', full_access_mode)
        )
        memory.current_state['component_state'] = deepcopy(
            final_state.get('component_state') or {}
        )
        memory.current_state['component_workspaces'] = deepcopy(
            final_state.get('component_workspaces') or {}
        )
        if final_state.get('active_design_ref'):
            memory.current_state['active_design_ref'] = final_state['active_design_ref']
        memory.current_state['selected_scheme_indices'] = final_state.get(
            'selected_scheme_indices', []
        )
        memory.current_state['performance_by_scheme'] = final_state.get(
            'performance_by_scheme', {}
        )

        if final_state.get('waiting_for_user'):
            assistant_message = final_state.get('user_question', '请提供更多信息')
            if not any(
                item.get('role') == 'assistant'
                and item.get('content') == assistant_message
                and item.get('turn_id') == turn_id
                for item in memory.conversation_history[history_start:]
            ):
                memory.add_assistant_message(assistant_message, turn_id=turn_id)
            waiting_expected = revision_tracker.expected()
            with repository.unit_of_work() as uow:
                uow.save_memory(session_id, memory)
                waiting_revision = uow.save_checkpoint(
                    session_id,
                    final_state,
                    'waiting',
                    expected_revision=waiting_expected,
                )
                uow.update_turn(
                    turn_id,
                    status='waiting',
                    intent=final_state.get('intent'),
                )
            _advance_checkpoint_revision(
                revision_tracker,
                expected=waiting_expected,
                saved_revision=waiting_revision,
            )
            _log_assistant_response_persisted(
                turn_id=turn_id,
                assistant_message=assistant_message,
                workflow_status='waiting_for_user',
            )
            response_data = {
                'message': assistant_message,
                'component_id': final_state.get('component_id', component_id),
                'planning_mode': final_state.get('planning_mode', planning_mode),
                'full_access_mode': bool(final_state.get('full_access_mode', False)),
                'requires_user_input': True,
                'type': 'question',
                'intent': final_state.get('intent', 'unknown'),
                'pending_agent': final_state.get('pending_agent'),
                'timestamp': _now(),
                'turn_id': turn_id,
                'workflow_status': 'waiting_for_user',
                'collaboration_log': final_state.get('collaboration_log', []),
            }
            response_data = _sanitize_public_payload(response_data)
            services.progress.publish(
                session_id,
                {
                    'type': 'complete',
                    'stage': 'waiting_for_user',
                    'progress': 100,
                    'message': assistant_message,
                },
                turn_id=turn_id,
            )
            return jsonify(response_data)

        final_error = final_state.get('error_message')
        assistant_message = services.runtime_config.extract_final_message(final_state)
        if not any(
            item.get('role') == 'assistant'
            and item.get('content') == assistant_message
            and item.get('turn_id') == turn_id
            for item in memory.conversation_history[history_start:]
        ):
            memory.add_assistant_message(assistant_message, turn_id=turn_id)
        terminal_status = 'failed' if final_error else 'succeeded'
        terminal_expected = revision_tracker.expected()
        with repository.unit_of_work() as uow:
            uow.save_memory(session_id, memory)
            terminal_revision = uow.save_checkpoint(
                session_id,
                final_state,
                'terminal',
                expected_revision=terminal_expected,
            )
            uow.update_turn(
                turn_id,
                status=terminal_status,
                intent=final_state.get('intent'),
                error=final_error,
            )
        _advance_checkpoint_revision(
            revision_tracker,
            expected=terminal_expected,
            saved_revision=terminal_revision,
        )
        _log_assistant_response_persisted(
            turn_id=turn_id,
            assistant_message=assistant_message,
            workflow_status='failed' if final_error else 'completed',
        )
        token_summary = (
            memory.get_token_summary() if hasattr(memory, 'get_token_summary') else {}
        )
        response_data = {
            'message': assistant_message,
            'component_id': final_state.get('component_id', component_id),
            'planning_mode': final_state.get('planning_mode', planning_mode),
            'full_access_mode': bool(final_state.get('full_access_mode', False)),
            'component_state': final_state.get('component_state'),
            'requires_user_input': False,
            'type': 'error' if final_error else 'response',
            'intent': final_state.get('intent', 'unknown'),
            'design_params': final_state.get('design_params'),
            'active_design_ref': final_state.get('active_design_ref'),
            'selected_scheme_indices': final_state.get('selected_scheme_indices', []),
            'performance_by_scheme': final_state.get('performance_by_scheme', {}),
            'evaluation_results': final_state.get('evaluation_results'),
            'visualization_path': _public_artifact_url_or_none(final_state.get('visualization_path')),
            'visualization_json_path': _public_artifact_url_or_none(final_state.get('visualization_json_path')),
            'visualization_all_schemes': _sanitize_visualization_schemes(final_state.get('_visualization_all_schemes')),
            'collaboration_log': final_state.get('collaboration_log', []),
            'agent_messages': final_state.get('agent_messages', []),
            'error': final_error,
            'timestamp': _now(),
            'turn_id': turn_id,
            'workflow_status': 'failed' if final_error else 'completed',
            'token_usage': token_summary,
        }
        response_data = _sanitize_public_payload(response_data)
        services.progress.publish(
            session_id,
            {
                'type': 'error' if final_error else 'complete',
                'stage': 'error' if final_error else 'all_complete',
                'progress': 0 if final_error else 100,
                'message': final_error or '任务已完成',
                'token_usage': token_summary,
            },
            turn_id=turn_id,
        )
        return jsonify(response_data), (422 if final_error else 200)
    except Exception as exc:
        traceback.print_exc()
        if memory is not None and workflow_state is not None:
            try:
                _stamp_new_messages(memory, history_start, turn_id)
                failed_expected = revision_tracker.expected()
                with repository.unit_of_work() as uow:
                    uow.save_memory(session_id, memory)
                    failed_revision = uow.save_checkpoint(
                        session_id,
                        workflow_state,
                        'terminal',
                        expected_revision=failed_expected,
                    )
                    uow.update_turn(
                        turn_id,
                        status='failed',
                        error={'type': type(exc).__name__, 'message': str(exc)},
                    )
                _advance_checkpoint_revision(
                    revision_tracker,
                    expected=failed_expected,
                    saved_revision=failed_revision,
                )
            except Exception:
                traceback.print_exc()
                try:
                    repository.update_turn(
                        turn_id,
                        status='failed',
                        error={
                            'type': type(exc).__name__,
                            'message': str(exc),
                        },
                    )
                except Exception:
                    traceback.print_exc()
        services.progress.publish(
            session_id,
            {
                'type': 'error',
                'stage': 'error',
                'progress': 0,
                'message': f'错误: {str(exc)}',
            },
            turn_id=turn_id,
        )
        return jsonify(
            _sanitize_public_payload({
                'error': f'处理请求时出错: {str(exc)}',
                'type': 'error',
                'turn_id': turn_id,
            })
        ), 500
    finally:
        if memory_token is not None:
            registry.deactivate(memory_token)
        services.state.end_exclusive(clear_active_job=True)


@blueprint.route('/api/history', methods=['GET'])
def get_history():
    try:
        session_id = validate_session_id(request.args.get('session_id', 'default'))
    except ValueError as exc:
        return jsonify({'error': sanitize_public_text(str(exc))}), 400
    services = get_web_services()
    memory = services.container.session_registry.get(session_id)
    summary = _find_session_summary(
        services.container.session_repository,
        session_id,
    )
    return jsonify(
        _sanitize_public_payload(
            {
            'history': _display_history(memory),
            'status': summary.get('status') if summary else None,
            'last_turn_status': summary.get('last_turn_status') if summary else None,
            'artifact_bytes': int(summary.get('artifact_bytes') or 0) if summary else 0,
            'continuation': summary.get('continuation') if summary else None,
            }
        )
    )


@blueprint.route('/api/collaboration_log', methods=['GET'])
def get_collaboration_log():
    try:
        session_id = validate_session_id(request.args.get('session_id', 'default'))
    except ValueError as exc:
        return jsonify({'error': sanitize_public_text(str(exc))}), 400
    services = get_web_services()
    session = services.state.sessions.get(session_id)
    state = session.get('state') if session else None
    if state is None:
        checkpoint = services.container.session_repository.get_checkpoint(session_id)
        state = checkpoint.get('state') if checkpoint else None
    if state:
        return jsonify(
            _sanitize_public_payload(
                {
                    'collaboration_log': state.get('collaboration_log', []),
                    'agent_messages': state.get('agent_messages', []),
                }
            )
        )
    return jsonify({'collaboration_log': [], 'agent_messages': []})


def _sanitize_visualization_schemes(value: object) -> list[object] | None:
    if not isinstance(value, list):
        return None
    return [_sanitize_public_payload(item) for item in value]


def _find_session_summary(repository, session_id: str) -> dict | None:
    return next(
        (
            item
            for item in repository.list_sessions(
                include_archived=True,
                include_trashed=True,
            )
            if item.get('session_id') == session_id
        ),
        None,
    )


__all__ = ['blueprint']
