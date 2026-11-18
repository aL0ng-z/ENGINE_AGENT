"""工程进程持有的调用队列、输入快照和授权。"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import logging
from secrets import randbits
from threading import RLock

from engine_agent.core.results import TaskResult
from engine_agent.engineering.catalog import CONFIG_FIELDS, metadata
from engine_agent.core.overall_inputs import bind_overall_inputs
from engine_agent.tooling.adapters.request_execution import RequestToolExecution
from engine_agent.tooling.engineering_catalog import starts_solver
from engine_agent.tooling.contracts import CancellationToken, ExecutionCancelled
from engine_agent.platform.runtime_settings import runtime_settings_payload

_logger = logging.getLogger("uvicorn.error.engineering")


def _log_call(record):
    _logger.info(
        "call_id=%s tool=%s state=%s run_ids=%s",
        record["call_id"],
        record["tool_name"],
        record["state"],
        record["run_ids"],
    )
    return record


class EngineeringService:
    def __init__(self, container):
        self.container = container
        self.settings = container.settings
        self.repo = container.session_repository
        self.specs = {s.name: s for s in container.registry.query()}
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="engineering")
        self.lock = RLock()
        self.closing = False
        self.queued = {}
        self.accepted_settings = {}
        self.active = {}

    def _runs(self, record):
        return [
            run["run_id"]
            for run in self.repo.list_runs(session_id=record["context_id"])
            if run["execution_id"] == record["call_id"]
        ]

    def envelope(self, record):
        if record is None:
            raise ValueError("未知的工程调用")
        out = {k: record[k] for k in ("context_id", "call_id", "state", "run_ids", "result")}
        if record["state"] == "running":
            out["run_ids"] = self._runs(record)
        if record["state"] == "awaiting_confirmation":
            out["resolved_inputs"] = record["resolved_inputs"]
        return out

    def submit(
        self, name, context_id, request_id, arguments=None, input_refs=None, constraints=None
    ):
        arguments, refs, constraints = (
            dict(arguments or {}),
            dict(input_refs or {}),
            dict(constraints or {}),
        )
        with self.lock:
            if self.closing:
                raise RuntimeError("工程服务正在关闭")
            spec = self.specs[name]
            if self.repo.get_call(context_id, request_id=request_id):
                old, _ = self.repo.accept_call(
                    context_id, request_id, name, arguments, refs, constraints
                )
                return self.envelope(old)
            context = self.repo.get_context(context_id)
            if not context or context["status"] != "active":
                raise ValueError("未知或不可写的工程上下文")
            # 受理前解析并验证，确认和重放消费同一组值。
            prepared_context = self.container.execution_context(
                session_id=context_id, execution_id="prepare", metadata={"settings": self.settings}
            )
            execution = RequestToolExecution(self.container.registry, prepared_context)
            values, bound_refs = bind_overall_inputs(
                spec.component, name, arguments, refs, execution.source_candidate_facts(refs)
            )
            for field, setting in CONFIG_FIELDS.get(name, {}).items():
                if field not in arguments:
                    values[field] = getattr(self.settings, setting)
            for field in ("source_run_id", "run_id", "overall_run_id", "candidate_id"):
                if field in spec.input_model.model_fields and field in refs:
                    if field in values and values[field] != refs[field]:
                        raise ValueError(f"输入与来源引用 {field} 不一致")
                    values[field] = refs[field]
            source = refs.get(spec.component) or refs
            if isinstance(source, dict) and source.get("artifact_id"):
                for field in ("geometry_reference", "geomturbo_path"):
                    if field in spec.input_model.model_fields:
                        values.setdefault(
                            field, "/api/artifacts/" + str(source["artifact_id"]).rsplit("/", 1)[-1]
                        )
            if name in {"cfd_status_check_tool", "structural_status_check_tool"}:
                run_id = refs.get("run_id") or refs.get("source_run_id")
                if run_id:
                    run = self.repo.get_run(run_id)
                    if not run or run["session_id"] != context_id:
                        raise ValueError("状态查询需要当前工程上下文的运行")
                    for field, column in (
                        ("task_id", "design_task_id"),
                        ("version", "design_version"),
                        ("scheme_index", "scheme_index"),
                    ):
                        if field in values and values[field] != run[column]:
                            raise ValueError("状态查询输入与运行编号不一致")
                        values[field] = run[column]
            if name.endswith("_design_tool"):
                seed = "random_seed" if name == "blade_design_tool" else "seed"
                if seed not in values or values[seed] is None:
                    values[seed] = randbits(31)
            if "_solve_stop_" in name and not values.get("run_id"):
                raise ValueError("停止求解必须指定 run_id")
            if values.get("run_id"):
                run = self.repo.get_run(values["run_id"])
                if not run or run.get("session_id") != context_id:
                    raise ValueError("运行编号不属于当前工程上下文")
            values = execution.prepare_tool_input(
                spec.component, name, values, input_refs=bound_refs
            )
            # 不展开隐含的 Pydantic 默认值，领域 handler 依赖 model_fields_set 区分显式输入。
            values = spec.input_model.model_validate(values).model_dump(
                mode="json", exclude_unset=True
            )
            solver = starts_solver(spec.component, name, values)
            if solver and constraints.get("allow_solver") is False:
                raise PermissionError("本次委派禁止启动求解")
            state = "awaiting_confirmation" if solver and not context["full_access"] else "queued"
            config = runtime_settings_payload(self.settings)
            snapshot = {
                "settings": {**config["values"], **config["read_only"]},
                "input_refs": bound_refs,
            }
            record, _ = self.repo.accept_call(
                context_id,
                request_id,
                name,
                arguments,
                refs,
                constraints,
                resolved_inputs=values,
                effective_config=snapshot,
                state=state,
            )
            self.accepted_settings[record["call_id"]] = self.settings
            _log_call(record)
            if state == "awaiting_confirmation":
                return self.envelope(record)
            if metadata(spec)["execution_mode"] == "background":
                self._queue(record)
                return self.envelope(record)
        return self.envelope(self._execute(record))

    def _queue(self, record):
        self.queued[record["call_id"]] = (
            record["context_id"],
            self.worker.submit(self._execute, record),
        )

    def _execute(self, record):
        call_id, context_id = record["call_id"], record["context_id"]
        with self.lock:
            self.queued.pop(call_id, None)
            current = self.repo.get_call(context_id, call_id=call_id)
            if current["state"] != "queued":
                return current
            self.repo.update_call(call_id, "running", expected_state="queued")
            token = CancellationToken()
            self.active[call_id] = (record, token)
            settings = self.accepted_settings.pop(call_id, None)
        spec = self.specs[record["tool_name"]]
        repo = self.repo

        class Progress:
            def emit(self, event):
                repo.add_call_event(call_id, {"payload": dict(event)})

        token_usage = []
        def tokens(input_tokens, output_tokens, caller, task_label):
            usage = {"input_tokens": input_tokens, "output_tokens": output_tokens,
                     "caller": caller, "task_label": task_label}
            token_usage.append(usage)
            Progress().emit({"stage": "token_usage", **usage})

        try:
            snapshot = record["effective_config"]
            settings = settings or replace(self.settings, **snapshot["settings"])
            context = self.container.execution_context(
                session_id=context_id,
                execution_id=call_id,
                turn_id=record["constraints"].get("turn_id") or call_id,
                progress_sink=Progress(),
                cancellation_token=token,
                metadata={
                    "settings": settings,
                    "compressor_settings": settings,
                    "input_refs": snapshot["input_refs"],
                    "tool_call_id": call_id,
                    "optimization_token_reporter": tokens,
                },
            )
            result = spec.invoke(record["resolved_inputs"], context).to_dict()
            state = {"partial": "partial", "stopped": "stopped", "error": "failed"}.get(
                result["status"], "succeeded"
            )
        except ExecutionCancelled as exc:
            stopped = getattr(exc, "completed_result", None) or TaskResult(
                "stopped", "工程服务正在关闭"
            )
            result, state = stopped.to_dict(), "stopped"
        except Exception as exc:
            result, state = (
                TaskResult("error", str(exc), {"error_type": type(exc).__name__}).to_dict(),
                "failed",
            )
        if token_usage:
            result["data"]["optimization_token_usage"] = token_usage
        try:
            return _log_call(
                self.repo.update_call(call_id, state, result=result, run_ids=self._runs(record))
            )
        except TypeError as exc:
            # 工程 handler 返回不可序列化的结果时也要写入可供重连的终态。
            result = TaskResult("error", str(exc), {"error_type": "invalid_result"}).to_dict()
            return _log_call(
                self.repo.update_call(call_id, "failed", result=result, run_ids=self._runs(record))
            )
        finally:
            with self.lock:
                self.active.pop(call_id, None)

    def confirm(self, context_id, call_id, approved):
        with self.lock:
            record = self.repo.get_call(context_id, call_id=call_id)
            if not record or record["state"] != "awaiting_confirmation":
                return self.envelope(record)
            if not approved:
                return self.cancel(context_id, call_id)
            if self.closing:
                raise RuntimeError("工程服务正在关闭")
            record = self.repo.update_call(
                call_id, "queued", expected_state="awaiting_confirmation"
            )
            self._queue(record)
            return self.envelope(record)

    def cancel(self, context_id, call_id):
        with self.lock:
            record = self.repo.get_call(context_id, call_id=call_id)
            if record and record["state"] in {"awaiting_confirmation", "queued"}:
                record = self.repo.update_call(
                    call_id,
                    "stopped",
                    expected_state=record["state"],
                    result=TaskResult("stopped", "已取消尚未执行的工程调用").to_dict(),
                )
                _log_call(record)
                self.accepted_settings.pop(call_id, None)
                future = self.queued.pop(call_id, None)
                if future:
                    future[1].cancel()
            return self.envelope(record)

    def close(self):
        with self.lock:
            self.closing = True
            for call_id, (context_id, _future) in list(self.queued.items()):
                self.cancel(context_id, call_id)
            active = list(self.active.values())
        # 先向求解器发送其自身支持的停止操作，保留返回结果和诊断。
        stop_tools = {
            "cfd": "cfd_solve_stop_tool",
            "characteristic": "cfd_solve_stop_tool",
            "turbine_simulation": "turbine_solve_stop_tool",
            "turbine_characteristic": "turbine_solve_stop_tool",
            "combustion_simulation": "combustion_solve_stop_tool",
        }
        for record, token in active:
            context_id, call_id = record["context_id"], record["call_id"]
            issued_stop = False
            for run in self.repo.list_runs(session_id=context_id, status="running"):
                stop_tool = stop_tools.get(run["kind"])
                if run["execution_id"] != call_id or not stop_tool:
                    continue
                context = self.container.execution_context(
                    session_id=context_id, execution_id="service_shutdown"
                )
                try:
                    result = self.specs[stop_tool].invoke({"run_id": run["run_id"]}, context)
                    event = result.to_dict()
                    issued_stop |= bool(result.data.get("matched_stop_handles"))
                except Exception as exc:
                    event = {"error": str(exc)}
                self.repo.add_call_event(
                    call_id,
                    {"payload": {"stage": "shutdown_stop", "run_id": run["run_id"], **event}},
                )
            if not issued_stop:
                token.cancel()
        self.worker.shutdown(wait=True)
        self.container.close()
