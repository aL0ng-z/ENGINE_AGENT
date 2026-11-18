"""前台对话与后台工程任务；任务图独立，工程产物仍归属原会话。"""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timezone
from threading import RLock
from types import SimpleNamespace
from uuid import uuid4

from engine_agent.agents.session import use_session_registry
from engine_agent.application.turns.responses import ChatTurnKind, ChatTurnResponse, conflict
from engine_agent.orchestration.adapters.langgraph.native_context import RECENT_TERMINAL_TASKS
from engine_agent.orchestration.adapters.langgraph.native_graph import NativeWorkflowError, TurnResult, WorkflowDetached
from engine_agent.platform.public_payload import sanitize_public_payload, sanitize_public_text
from engine_agent.orchestration.presentation.tool_views import tool_visualizations
from engine_agent.tooling.contracts import CancellationToken, ExecutionCancelled

from .native_state import (
    _ENGINEERING_FIELDS,
    build_native_accepted_state,
    project_native_display,
    merge_native_result,
)
from .runtime import ServiceClosing


def _now():
    return datetime.now(timezone.utc).isoformat()


class WorkflowUnavailable(RuntimeError):
    """当前没有可执行任务的工作流；不得消耗已保存的等待位置。"""


class BackgroundTaskService:
    def __init__(self, services):
        self.services = services
        self.repository = services.container.session_repository
        # 现有工程运行时共享模型和本机软件，先保持工程执行串行；前台对话不占此队列。
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="engineering-task")
        self._lock = RLock()
        self._conversation_locks = {}
        self._session_lifecycle_locks = {}
        self._tokens = {}
        self._futures = {}

    def close(self):
        self.executor.shutdown(wait=True)

    def request_shutdown(self):
        """只停止本进程仍在排队/运行的任务；保留等待回答的位置。"""
        sessions = set()
        with self._lock:
            for task_id, future in tuple(self._futures.items()):
                if future.done():
                    continue
                task = self.repository.get_task(task_id)
                if task and task["status"] in {"queued", "running", "stopping"}:
                    sessions.add(task["session_id"])
                    self.cancel(task["session_id"], task_id)
        return sessions

    def resume_pending(self, workflow):
        """重新接管本进程退出前排队和运行中的编排任务。"""
        if self.services.engineering is None or workflow is None:
            return
        with self._lock:
            for state in self.repository.pending_foreground_turns():
                self.executor.submit(self._resume_foreground, workflow, state)
            for task in self.repository.list_tasks():
                task_id = task["run_id"]
                if task_id in self._futures:
                    continue
                if task["status"] == "stopping":
                    with self.repository.unit_of_work() as uow:
                        uow.save_task(task_id=task_id, status="stopped")
                        uow.update_turn(task["turn_id"], status="stopped")
                elif task["status"] in {"queued", "running"}:
                    self.repository.update_task(task_id, status="queued")
                    self._enqueue(task_id, workflow, resume_pending=True)

    def _resume_foreground(self, workflow, state):
        from engine_agent.application.turns.commands import ChatTurnCommand
        from .chat_turn import build_chat_turn_use_case

        command = ChatTurnCommand(
            session_id=state["session_id"], turn_id=state["turn_id"],
            user_message=state["user_input"], language=state.get("language", "zh"),
            workspace_component_id=state.get("workspace_component_id", "performance"),
            planning_mode=state.get("planning_mode"),
        )
        with self.services.state.execution_lock:
            build_chat_turn_use_case(self.services).execute(command, workflow=workflow, resume_pending=True)

    def has_pending_tasks(self):
        with self._lock:
            return any(not future.done() for future in self._futures.values())

    def conversation_lock(self, session_id):
        with self._lock:
            return self._conversation_locks.setdefault(session_id, RLock())

    def session_lifecycle_lock(self, session_id):
        """协调快照读取与会话文件迁移；不覆盖模型调用或工程执行。"""
        with self._lock:
            return self._session_lifecycle_locks.setdefault(session_id, RLock())

    def _require_available_session(self, session_id):
        if self.repository.get_session_status(session_id) == "trashed":
            raise ValueError("会话位于回收站，请先恢复")

    def _require_workflow(self):
        self.services.runtime_config.require_open()
        workflow = self.services.runtime_config.workflow
        if workflow is None:
            raise WorkflowUnavailable("请先配置 API，再继续后台任务。")
        return workflow

    def _owned_task(self, session_id, task_id):
        self._require_available_session(session_id)
        task = self.repository.get_task(task_id)
        if not task or task["session_id"] != session_id:
            raise ValueError("未找到当前会话的后台任务")
        return task

    def conversation_task_summaries(self, session_id):
        summaries = self.repository.conversation_task_rows(session_id, RECENT_TERMINAL_TASKS)
        omitted = 0
        for task in summaries:
            omitted = max(omitted, task.pop("omitted"))
            task["event"] = self.services.progress.latest_event(session_id, task.pop("turn_id"))
            if task["status"] == "succeeded":
                task["status"] = "completed"
            task["goal"] = task["goal"] or ""
            task["message"] = task["message"] or ""
        if omitted:
            summaries.append({"older_terminal_task_count": omitted})
        return sanitize_public_payload(summaries)

    def list_tasks(self, session_id, *, since=None):
        with self._lock:
            result = []
            rows = (
                self.repository.updated_agent_tasks(session_id, since)
                if since
                else self.repository.list_tasks(session_id=session_id)
            )
            for task in rows:
                data = task.get("metadata") or {}
                logs = data.get("agent_events", data.get("result", {}).get("collaboration_log", []))
                agent_events = [
                    {**event, "event_id": event.get("event_id") or f"{task['run_id']}:{index}",
                     "sequence": index + 1}
                    for index, event in enumerate(logs)
                    if event.get("stage") == "agent_status"
                ]
                agent_event = self.services.progress.latest_event(
                    session_id, task["turn_id"], stage="agent_status"
                )
                if agent_events:
                    agent_event = agent_events[-1]
                display_result = deepcopy(data.get("result", {}))
                display_result["component_workspaces"] = deepcopy(data.get("workspace_updates", {}))
                if "tool_results" in display_result:
                    views = []
                    for fact in display_result["tool_results"]:
                        component = fact["component"]
                        views.extend(tool_visualizations(fact.get("data"), component_id=component,
                            display_target="chat_only" if "b2b" in fact["tool"] else None))
                    display_result["_visualization_all_schemes"] = views
                    for component, workspace in display_result["component_workspaces"].items():
                        workspace["_visualization_all_schemes"] = [v for v in views if v["component_id"] == component]
                result.append(
                    {
                        "task_id": task["run_id"],
                        "turn_id": task["turn_id"],
                        "status": "completed" if task["status"] == "succeeded" else task["status"],
                        "goal": data.get("goal", ""),
                        "display_title": data.get("state", {}).get("parameter_input") or data.get("goal", ""),
                        "created_at": task["created_at"],
                        "notification_id": data.get("notification_id"),
                        "technical_details_requested": display_result.get("technical_details_requested", False),
                        "message": data.get("message", ""),
                        "messages": data.get("messages", []),
                        "result": display_result,
                        "event": self.services.progress.latest_event(session_id, task["turn_id"]),
                        "agent_event": agent_event,
                        "agent_events": agent_events,
                        "revision": task["revision"],
                        "updated_at": task["updated_at"],
                    }
                )
            return sanitize_public_payload(result)

    def snapshot(self, session_id, *, since=None):
        """任务历史与当前工作区一起读取，历史任务不决定当前方案。"""
        from engine_agent.agents.session.workspace import collect_component_workspaces

        with self._lock:
            tasks = self.list_tasks(session_id, since=since)
            memory = self.repository.load(session_id) or {}
            state = memory.get("current_state")
            workspaces = collect_component_workspaces(state) if state else {}
            return sanitize_public_payload({"tasks": tasks, "component_workspaces": workspaces})

    def submit(self, state, goal, *, input_refs=None):
        self._require_available_session(state["session_id"])
        task_id = "task_" + uuid4().hex[:16]
        turn_id = "turn_" + uuid4().hex[:16]
        initial = deepcopy(state)
        # 保留原文中的精确参数；后台总师负责完整任务中的依赖和多层委派。
        initial.update(
            user_input=f"用户原始请求：\n{state['user_input']}\n\n工程任务：\n{goal}",
            parameter_input=state["user_input"],
            turn_id=turn_id,
            execution_id=task_id,
            input_refs=deepcopy(input_refs or state.get("input_refs", {})),
        )
        with self.services.runtime_config.lifecycle_lock, self._lock:
            workflow = self._require_workflow()
            self._require_available_session(state["session_id"])
            with self.repository.unit_of_work() as uow:
                uow.begin_turn(state["session_id"], turn_id, status="accepted")
                uow.save_task(
                    task_id=task_id,
                    session_id=state["session_id"],
                    turn_id=turn_id,
                    status="queued",
                    metadata={"goal": goal, "state": initial, "messages": []},
                )
            self._enqueue(task_id, workflow)
        return {
            "task_id": task_id,
            "status": "queued",
            "message": "任务已提交，完成后会通知；可以继续对话。",
        }

    def reply(self, session_id, task_id, message):
        with self.services.runtime_config.lifecycle_lock, self._lock:
            workflow = self._require_workflow()
            self._require_available_session(session_id)
            task = self._owned_task(session_id, task_id)
            if task["status"] != "waiting":
                raise ValueError("该任务当前没有等待回答，请新建任务")
            data = task["metadata"]
            data["state"]["user_input"] = message
            data["messages"].append({"role": "user", "content": message})
            data["message"] = "已收到回答，等待继续执行"
            self.repository.update_task(task_id, status="queued", metadata=data)
            self.repository.update_turn(task["turn_id"], status="accepted")
            self._enqueue(task_id, workflow)
        return {"task_id": task_id, "status": "queued"}

    def cancel(self, session_id, task_id):
        with self._lock:
            task = self._owned_task(session_id, task_id)
            if task["status"] in {"queued", "waiting"}:
                token = self._tokens.get(task_id)
                if token:
                    token.cancel()
                data = task["metadata"]
                if self.services.engineering is not None:
                    call_id = (data.get("result") or {}).get("pending_call_id")
                    if call_id:
                        self.services.engineering.call("call_cancel", {
                            "context_id": session_id, "call_id": call_id,
                        })
                data["message"] = "已取消任务的后续步骤。"
                data["messages"].append({"role": "assistant", "content": data["message"]})
                memory = self.services.container.session_registry.get(session_id)
                with memory._lock:
                    memory.add_assistant_message(
                        f"后台任务 {task_id}：\n{data['message']}",
                        turn_id=task["turn_id"],
                    )
                    data["notification_id"] = memory.conversation_history[-1]["message_id"]
                    with self.repository.unit_of_work() as uow:
                        uow.save_task(task_id=task_id, status="stopped", metadata=data)
                        uow.update_turn(task["turn_id"], status="stopped")
                        uow.save_memory(session_id, memory)
                workflow = self.services.runtime_config.workflow
                if hasattr(workflow, "checkpointer"):
                    workflow.cancel(task_id)
            elif task["status"] in {"running", "stopping"}:
                token = self._tokens.get(task_id)
                if token is not None:
                    token.cancel()
                    self.repository.update_task(task_id, status="stopping")
                else:
                    self.repository.update_task(task_id, status="interrupted")
                    self.repository.update_turn(task["turn_id"], status="interrupted")
            return {"task_id": task_id, "status": self.repository.get_task(task_id)["status"]}

    def _enqueue(self, task_id, workflow, *, resume_pending=False):
        token = CancellationToken()
        self._tokens[task_id] = token
        self._futures[task_id] = self.executor.submit(self._run, task_id, workflow, token, resume_pending)

    def _run(self, task_id, workflow, token, resume_pending):
        services = self.services
        # 与原来的直接工程 API、配置和会话删除互斥；主对话使用独立入口。
        with services.state.execution_lock:
            if services.engineering is not None and services.runtime_config.closing:
                return
            with self._lock:
                task = self.repository.get_task(task_id)
                if not task or task["status"] != "queued":
                    self._tokens.pop(task_id, None)
                    self._futures.pop(task_id, None)
                    return
                data = task["metadata"]
                state = data["state"]
                session_id, turn_id = task["session_id"], task["turn_id"]
                if self.repository.get_session_status(session_id) == "trashed":
                    self.repository.update_task(task_id, status="stopped")
                    self.repository.update_turn(turn_id, status="stopped")
                    self._tokens.pop(task_id, None)
                    self._futures.pop(task_id, None)
                    return
                first_start = not task.get("started_at")
                self.repository.update_task(
                    task_id, status="running", started_at=task.get("started_at") or _now()
                )
                self.repository.update_turn(turn_id, status="running")
                services.progress.clear(session_id, turn_id=turn_id)
            services.state.active_job_session_id = session_id
            registry = services.container.session_registry
            memory = registry.get(session_id)
            baseline = deepcopy(data.get("result") or state)
            with memory._lock:
                state["full_access_mode"] = bool(memory.current_state.get("full_access_mode", False))
                if first_start:
                    latest = build_native_accepted_state(
                        state["user_input"],
                        state.get("language", "zh"),
                        memory.current_state,
                        session_id=session_id,
                        turn_id=turn_id,
                        execution_id=task_id,
                        workspace_component_id=state.get("workspace_component_id"),
                        planning_mode=state.get("planning_mode"),
                        full_access_mode=state.get("full_access_mode", False),
                    )
                    for key in _ENGINEERING_FIELDS | {"component_workspaces"}:
                        if key in latest:
                            state[key] = latest[key]
                    baseline = deepcopy(state)

            def emit_progress(event):
                if event.get("stage") == "agent_status":
                    with self._lock:
                        data.setdefault("agent_events", []).append(deepcopy(dict(event)))
                        self.repository.update_task(task_id, metadata=data)
                services.progress.forward_engineering_event(
                    session_id, dict(event), turn_id=turn_id
                )

            def publish_tool_results(result):
                nonlocal baseline
                result = project_native_display(result)
                with self._lock, memory._lock:
                    updates = merge_native_result(memory.current_state, result, baseline=baseline)
                    data.setdefault("workspace_updates", {}).update(updates)
                    data["result"] = result
                    with self.repository.unit_of_work() as uow:
                        uow.save_memory(session_id, memory)
                        uow.save_task(task_id=task_id, metadata=data)
                    baseline = deepcopy(result)

            execution = None
            try:
                with (
                    registry.session(session_id),
                    use_session_registry(registry),
                    services.callbacks.bind(session_id, turn_id),
                    services.container.agent_execution_scope(
                        session_id=session_id,
                        execution_id=task_id,
                        turn_id=turn_id,
                        cancellation_token=token,
                        progress_sink=SimpleNamespace(emit=emit_progress),
                        metadata={
                            "settings": services.runtime_config.settings,
                            "graph_thread_id": task_id,
                            "resume_pending": resume_pending,
                            "on_tool_results": publish_tool_results,
                            "presentation_sink": services.callbacks.presentation_sink(
                                session_id, turn_id
                            ),
                        },
                    ) as execution,
                ):
                    result = project_native_display(workflow.run_turn(state, history=[]))
                status = (
                    "waiting"
                    if result.get("waiting_for_user")
                    else result.get("workflow_status", "completed")
                )
                message = (
                    result.get("user_question")
                    if status == "waiting"
                    else result.get("final_result")
                )
                message = message or result.get("error_message") or "任务已结束"
            except WorkflowDetached:
                with self._lock:
                    self._tokens.pop(task_id, None)
                    self._futures.pop(task_id, None)
                return
            except ExecutionCancelled as exc:
                result = project_native_display(getattr(exc, "recovery_state", {}))
                status, message = "stopped", "已取消任务的后续步骤。"
            except Exception as exc:
                result = (
                    project_native_display(exc.recovery_state)
                    if isinstance(exc, NativeWorkflowError)
                    else {}
                )
                status, message = "failed", sanitize_public_text(str(exc))
            finally:
                services.state.active_job_session_id = None

            if execution is not None:
                result["_turn_run_ids"] = list(
                    dict.fromkeys(
                        [
                            *result.get("_turn_run_ids", []),
                            *execution.request_execution.run_ids,
                        ]
                    )
                )

            with self._lock:
                if token.is_cancelled:
                    status, message = "stopped", "已取消任务的后续步骤。"
                    result.update(workflow_status="stopped", waiting_for_user=False, pending_interaction=None)
                data["result"] = result
                data["message"] = message
                technical = bool(result.get("technical_details_requested"))
                data["messages"].append({"role": "assistant", "content": message,
                                         "technical_details_requested": technical})
                # 下一次明确答复从本任务的图恢复；不会读取主对话的图或 pending 状态。
                data["state"] = {**state, **result}
                with memory._lock:
                    data.setdefault("workspace_updates", {}).update(
                        merge_native_result(memory.current_state, result, baseline=baseline)
                    )
                    notification = f"后台任务 {task_id}：\n{message}"
                    memory.add_assistant_message(notification, turn_id=turn_id,
                                                 technical_details_requested=technical)
                    data["notification_id"] = memory.conversation_history[-1]["message_id"]
                    saved_status = "succeeded" if status == "completed" else status
                    with self.repository.unit_of_work() as uow:
                        uow.save_memory(session_id, memory)
                        uow.save_task(
                            task_id=task_id,
                            status=saved_status,
                            metadata=data,
                            finished_at=None if status == "waiting" else _now(),
                        )
                        uow.update_turn(turn_id, status=saved_status)
                self._tokens.pop(task_id, None)
                self._futures.pop(task_id, None)
            if status == "stopped" and hasattr(workflow, "checkpointer"):
                workflow.cancel(task_id)
            services.progress.publish(
                session_id,
                {"type": "complete", "stage": status, "message": message, "progress": 100},
                turn_id=turn_id,
            )

    def converse(self, command, workflow):
        lock = self.conversation_lock(command.session_id)
        if not lock.acquire(blocking=False):
            return ChatTurnResponse(
                ChatTurnKind.BUSY, {"type": "busy", "error": "上一条对话正在回复，请稍后发送。"}, 1
            )
        try:
            if self.repository.get_session_status(command.session_id) == "trashed":
                return ChatTurnResponse(
                    ChatTurnKind.CONFLICT, {"error": "会话位于回收站，请先恢复"}
                )
            with self.services.container.session_registry.session(command.session_id):
                return self._converse(command, workflow)
        finally:
            lock.release()

    def _converse(self, command, workflow):
        session_id = command.session_id
        turn_id = command.turn_id or "turn_" + uuid4().hex[:16]
        if self.repository.get_turn(turn_id) is not None:
            return conflict(turn_id)
        registry = self.services.container.session_registry
        memory = registry.get(session_id)
        with memory._lock:
            previous = deepcopy(memory.current_state)
            full_access = bool(previous.get("full_access_mode", False))
            state = build_native_accepted_state(
                command.user_message,
                command.language,
                previous,
                session_id=session_id,
                turn_id=turn_id,
                execution_id=turn_id,
                workspace_component_id=command.workspace_component_id,
                planning_mode=command.planning_mode,
                full_access_mode=full_access,
            )
            memory.current_state.update(
                planning_mode=state["planning_mode"],
                component_id="chief",
                workspace_component_id=command.workspace_component_id,
                component_workspaces=deepcopy(state["component_workspaces"]),
                native_checkpointing=True,
            )
            memory.add_user_message(command.user_message, turn_id=turn_id)
            history = deepcopy(memory.conversation_history)
            with self.repository.unit_of_work() as uow:
                uow.save_memory(session_id, memory)
                uow.begin_turn(session_id, turn_id, status="running")
        submitted_tasks = []
        technical = False

        def submit_task(goal, **kwargs):
            submitted = self.submit(state, goal, **kwargs)
            submitted_tasks.append(submitted)
            return submitted

        try:
            result = workflow.converse(
                state,
                history=history,
                submit_task=submit_task,
                list_tasks=lambda: self.conversation_task_summaries(session_id),
                reply_to_task=lambda task_id: self.reply(session_id, task_id, command.user_message),
            )
            if not isinstance(result, TurnResult):
                raise TypeError("对话工作流必须返回 TurnResult")
            outcome = result.status
            message, issues = result.summary, result.issues
            technical = result.technical_details_requested
            if submitted_tasks and outcome != "failed":
                message = (
                    "Task submitted. I'll notify you when results are ready."
                    if state["language"] == "en" else "已提交工程任务，结果就绪后会通知你。"
                )
                technical = False
            kind, status = {
                "completed": (ChatTurnKind.COMPLETED, "succeeded"),
                "partial": (ChatTurnKind.PARTIAL, "partial"),
                "failed": (ChatTurnKind.WORKFLOW_FAILED, "failed"),
            }[outcome]
        except (WorkflowUnavailable, ServiceClosing) as exc:
            message = sanitize_public_text(str(exc))
            kind, status, outcome, issues = ChatTurnKind.UNCONFIGURED, "failed", "failed", [message]
        except Exception as exc:
            message = sanitize_public_text(str(exc))
            kind, status, outcome, issues = ChatTurnKind.INTERNAL_FAILURE, "failed", "failed", [message]
        with memory._lock:
            memory.add_assistant_message(message, turn_id=turn_id,
                                         technical_details_requested=technical)
            message_id = memory.conversation_history[-1]["message_id"]
            full_access = bool(memory.current_state.get("full_access_mode", False))
            memory.current_state.update(workflow_status=outcome, issues=issues)
            with self.repository.unit_of_work() as uow:
                uow.save_memory(session_id, memory)
                uow.update_turn(turn_id, status=status, error={"issues": issues} if issues else None)
        self.services.progress.publish(
            session_id,
            {
                "type": "error" if status == "failed" else "complete",
                "stage": "error" if status == "failed" else "partial" if status == "partial" else "all_complete",
                "workflow_status": outcome,
                "issues": issues,
                "message": message,
                "progress": 100,
            },
            turn_id=turn_id,
        )
        return ChatTurnResponse(
            kind,
            sanitize_public_payload(
                {
                    "message": message,
                    "message_id": message_id,
                    "submitted_tasks": submitted_tasks,
                    "technical_details_requested": technical,
                    "turn_id": turn_id,
                    "type": "error" if status == "failed" else "response",
                    "error": message if status == "failed" else None,
                    "workflow_status": outcome,
                    "issues": issues,
                    "requires_user_input": False,
                    "planning_mode": state["planning_mode"],
                    "full_access_mode": full_access,
                    "component_id": command.workspace_component_id,
                }
            ),
        )
