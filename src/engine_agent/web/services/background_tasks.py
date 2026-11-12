"""前台对话与后台工程任务；任务图独立，工程产物仍归属原会话。"""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timezone
from threading import Lock, RLock
from types import SimpleNamespace
from uuid import uuid4

from engine_agent.agents.session import use_session_registry
from engine_agent.application.turns.responses import ChatTurnKind, ChatTurnResponse, conflict
from engine_agent.orchestration.adapters.langgraph.native_graph import NativeWorkflowError
from engine_agent.platform.public_payload import sanitize_public_payload, sanitize_public_text
from engine_agent.tooling.contracts import CancellationToken, ExecutionCancelled

from .native_state import _ENGINEERING_FIELDS, build_native_accepted_state, project_native_display


def _now():
    return datetime.now(timezone.utc).isoformat()


class BackgroundTaskService:
    def __init__(self, services):
        self.services = services
        self.repository = services.container.session_repository
        # 现有工程运行时共享模型和本机软件，先保持工程执行串行；前台对话不占此队列。
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="engineering-task")
        self._lock = RLock()
        self._conversation_locks = {}
        self._tokens = {}
        self._futures = {}
        for status in ("queued", "stopping"):
            for task in self.repository.list_runs(kind="agent_task", status=status):
                self.repository.update_run(task["run_id"], status="interrupted")
                self.repository.update_turn(task["turn_id"], status="interrupted")

    def close(self):
        self.executor.shutdown(wait=True)

    def _owned_task(self, session_id, task_id):
        task = self.repository.get_run(task_id)
        if not task or task["session_id"] != session_id or task["kind"] != "agent_task":
            raise ValueError("未找到当前会话的后台任务")
        return task

    def list_tasks(self, session_id):
        with self._lock:
            result = []
            for task in self.repository.list_runs(session_id=session_id, kind="agent_task"):
                data = task.get("metadata") or {}
                result.append(
                    {
                        "task_id": task["run_id"],
                        "turn_id": task["turn_id"],
                        "status": "completed" if task["status"] == "succeeded" else task["status"],
                        "goal": data.get("goal", ""),
                        "message": data.get("message", ""),
                        "messages": data.get("messages", []),
                        "result": {
                            **data.get("result", {}),
                            "component_workspaces": data.get("workspace_updates", {}),
                        },
                        "event": self.services.progress.latest_event(session_id, task["turn_id"]),
                        "agent_event": self.services.progress.latest_event(
                            session_id, task["turn_id"], stage="agent_status"
                        ),
                        "updated_at": task["updated_at"],
                    }
                )
            return sanitize_public_payload(result)

    def submit(self, state, goal):
        task_id = "task_" + uuid4().hex[:16]
        turn_id = "turn_" + uuid4().hex[:16]
        initial = deepcopy(state)
        # 保留原文中的精确参数；后台总师负责完整任务中的依赖和多层委派。
        initial.update(
            user_input=f"用户原始请求：\n{state['user_input']}\n\n工程任务：\n{goal}",
            parameter_input=state["user_input"],
            turn_id=turn_id,
            execution_id=task_id,
        )
        with self._lock:
            with self.repository.unit_of_work() as uow:
                uow.begin_turn(state["session_id"], turn_id, status="accepted")
                uow.save_run(
                    run_id=task_id,
                    session_id=state["session_id"],
                    turn_id=turn_id,
                    kind="agent_task",
                    status="queued",
                    metadata={"goal": goal, "state": initial, "messages": []},
                )
            self._enqueue(task_id)
        return {
            "task_id": task_id,
            "status": "queued",
            "message": "任务已提交，完成后会通知；可以继续对话。",
        }

    def reply(self, session_id, task_id, message):
        with self._lock:
            task = self._owned_task(session_id, task_id)
            if task["status"] != "waiting":
                raise ValueError("该任务当前没有等待回答，请新建任务")
            data = task["metadata"]
            data["state"]["user_input"] = message
            data["messages"].append({"role": "user", "content": message})
            data["message"] = "已收到回答，等待继续执行"
            self.repository.update_run(task_id, status="queued", metadata=data)
            self.repository.update_turn(task["turn_id"], status="accepted")
            self._enqueue(task_id)
        return {"task_id": task_id, "status": "queued"}

    def cancel(self, session_id, task_id):
        with self._lock:
            task = self._owned_task(session_id, task_id)
            if task["status"] in {"queued", "waiting"}:
                token = self._tokens.get(task_id)
                if token:
                    token.cancel()
                data = task["metadata"]
                data["message"] = "已取消任务的后续步骤。"
                data["messages"].append({"role": "assistant", "content": data["message"]})
                memory = self.services.container.session_registry.get(session_id)
                with memory._lock:
                    memory.add_assistant_message(
                        f"后台任务 {task_id}：\n{data['message']}",
                        turn_id=task["turn_id"],
                    )
                    with self.repository.unit_of_work() as uow:
                        uow.save_run(run_id=task_id, status="stopped", metadata=data)
                        uow.update_turn(task["turn_id"], status="stopped")
                        uow.save_memory(session_id, memory)
            elif task["status"] in {"running", "stopping"}:
                self._tokens[task_id].cancel()
                self.repository.update_run(task_id, status="stopping")
            return {"task_id": task_id, "status": self.repository.get_run(task_id)["status"]}

    def _enqueue(self, task_id):
        token = CancellationToken()
        self._tokens[task_id] = token
        workflow = self.services.runtime_config.workflow
        self._futures[task_id] = self.executor.submit(self._run, task_id, workflow, token)

    def _run(self, task_id, workflow, token):
        services = self.services
        # 与原来的直接工程 API、配置和会话删除互斥；主对话使用独立入口。
        with services.state.execution_lock:
            with self._lock:
                task = self.repository.get_run(task_id)
                if not task or task["status"] != "queued":
                    self._tokens.pop(task_id, None)
                    self._futures.pop(task_id, None)
                    return
                data = task["metadata"]
                state = data["state"]
                session_id, turn_id = task["session_id"], task["turn_id"]
                if self.repository.get_session_status(session_id) == "trashed":
                    self.repository.update_run(task_id, status="stopped")
                    self.repository.update_turn(turn_id, status="stopped")
                    self._tokens.pop(task_id, None)
                    self._futures.pop(task_id, None)
                    return
                self.repository.update_run(task_id, status="running", started_at=_now())
                self.repository.update_turn(turn_id, status="running")
                services.progress.clear(session_id, turn_id=turn_id)
            services.state.active_job_session_id = session_id
            registry = services.container.session_registry
            memory = registry.get(session_id)

            def emit_progress(event):
                services.progress.forward_engineering_event(
                    session_id, dict(event), turn_id=turn_id
                )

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
                            "presentation_sink": services.callbacks.presentation_sink(
                                session_id, turn_id
                            ),
                        },
                    ) as execution,
                ):
                    result = project_native_display(workflow.run_turn(state, history=[]))
                    result["_turn_run_ids"] = list(
                        dict.fromkeys(
                            [
                                *result.get("_turn_run_ids", []),
                                *execution.request_execution.run_ids,
                            ]
                        )
                    )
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
            except ExecutionCancelled:
                result, status, message = {}, "stopped", "已取消任务的后续步骤。"
            except Exception as exc:
                result = (
                    project_native_display(exc.recovery_state)
                    if isinstance(exc, NativeWorkflowError)
                    else {}
                )
                status, message = "failed", sanitize_public_text(str(exc))
            finally:
                services.state.active_job_session_id = None

            with self._lock:
                data["result"] = result
                data["workspace_updates"] = {
                    component: workspace
                    for component, workspace in result.get("component_workspaces", {}).items()
                    if workspace != state.get("component_workspaces", {}).get(component)
                }
                data["message"] = message
                data["messages"].append({"role": "assistant", "content": message})
                # 下一次明确答复从本任务的图恢复；不会读取主对话的图或 pending 状态。
                data["state"] = {**state, **result}
                with memory._lock:
                    for key in _ENGINEERING_FIELDS:
                        if key in result and result[key] != state.get(key):
                            memory.current_state[key] = deepcopy(result[key])
                    workspaces = memory.current_state.setdefault("component_workspaces", {})
                    for component, workspace in result.get("component_workspaces", {}).items():
                        if workspace != state.get("component_workspaces", {}).get(component):
                            workspaces[component] = deepcopy(workspace)
                    notification = f"后台任务 {task_id}：\n{message}"
                    memory.add_assistant_message(notification, turn_id=turn_id)
                    saved_status = "succeeded" if status == "completed" else status
                    with self.repository.unit_of_work() as uow:
                        uow.save_memory(session_id, memory)
                        uow.save_run(
                            run_id=task_id,
                            status=saved_status,
                            metadata=data,
                            finished_at=None if status == "waiting" else _now(),
                        )
                        uow.update_turn(turn_id, status=saved_status)
                self._tokens.pop(task_id, None)
                self._futures.pop(task_id, None)
            services.progress.publish(
                session_id,
                {"type": "complete", "stage": status, "message": message, "progress": 100},
                turn_id=turn_id,
            )

    def converse(self, command, workflow):
        with self._lock:
            lock = self._conversation_locks.setdefault(command.session_id, Lock())
        if not lock.acquire(blocking=False):
            return ChatTurnResponse(
                ChatTurnKind.BUSY, {"type": "busy", "error": "上一条对话正在回复，请稍后发送。"}, 1
            )
        try:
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
            full_access = (
                previous.get("full_access_mode", False)
                if command.full_access_mode is None
                else command.full_access_mode
            )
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
                full_access_mode=full_access, planning_mode=state["planning_mode"]
            )
            memory.add_user_message(command.user_message, turn_id=turn_id)
            history = deepcopy(memory.conversation_history)
            with self.repository.unit_of_work() as uow:
                uow.save_memory(session_id, memory)
                uow.begin_turn(session_id, turn_id, status="running")
        try:
            message = workflow.converse(
                state,
                history=history,
                submit_task=lambda goal: self.submit(state, goal),
                list_tasks=lambda: [
                    {k: task[k] for k in ("task_id", "goal", "status", "message", "event")}
                    for task in self.list_tasks(session_id)
                ],
                reply_to_task=lambda task_id: self.reply(session_id, task_id, command.user_message),
            )
            kind, status = ChatTurnKind.COMPLETED, "succeeded"
        except Exception as exc:
            message = sanitize_public_text(str(exc))
            kind, status = ChatTurnKind.INTERNAL_FAILURE, "failed"
        with memory._lock:
            memory.add_assistant_message(message, turn_id=turn_id)
            with self.repository.unit_of_work() as uow:
                uow.save_memory(session_id, memory)
                uow.update_turn(turn_id, status=status)
        self.services.progress.publish(
            session_id,
            {
                "type": "error" if status == "failed" else "complete",
                "stage": "error" if status == "failed" else "all_complete",
                "workflow_status": "failed" if status == "failed" else "completed",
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
                    "turn_id": turn_id,
                    "type": "response" if status == "succeeded" else "error",
                    "error": message if status == "failed" else None,
                    "workflow_status": "completed" if status == "succeeded" else "failed",
                    "requires_user_input": False,
                    "planning_mode": state["planning_mode"],
                    "full_access_mode": full_access,
                    "component_id": command.workspace_component_id,
                }
            ),
        )
