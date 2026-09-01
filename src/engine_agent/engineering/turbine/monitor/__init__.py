"""Unified solver monitor public API."""

from .cfx import (
    CfxOutParser,
    ConvergenceRecord,
    OutputFileCursor,
    capture_output_cursor,
    dashboard_snapshot,
    parse_cfx_out,
    parse_completed_cfx_out,
    resolve_output_start,
    save_convergence_outputs,
    tail_cfx_out,
)
from .dashboard import dashboard_html
from .performance import (
    MonitorSnapshot as PerformanceSnapshot,
    discover_available_variables,
    export_monitor_snapshot,
    plot_performance_png,
    resolve_cfx_mondata_path,
    select_monitor_variables,
    snapshot_to_payload,
)
from .sampling import PerformanceSamplingService
from .client import (
    MonitorClient,
    NullMonitorClient,
    PipelineMonitor,
    create_monitor_client,
)
from .evidence import (
    EvidenceStability,
    FinalEvidence,
    expected_evidence_paths,
    publish_final_evidence,
    resolve_cfx_mondata_executable,
)
from .lifecycle import DashboardLifecycle, start_dashboard_lifecycle
from .service import (
    DashboardService,
    MACHINE_PROFILES,
    MonitorConflictError,
    MonitorContractError,
    MonitorNotFoundError,
    MonitorStateStore,
    serve_dashboard,
    validate_loopback_host,
)

__all__ = [
    "CfxOutParser",
    "ConvergenceRecord",
    "DashboardLifecycle",
    "DashboardService",
    "MACHINE_PROFILES",
    "EvidenceStability",
    "FinalEvidence",
    "MonitorClient",
    "MonitorConflictError",
    "MonitorContractError",
    "MonitorNotFoundError",
    "MonitorStateStore",
    "NullMonitorClient",
    "OutputFileCursor",
    "PerformanceSamplingService",
    "PerformanceSnapshot",
    "PipelineMonitor",
    "capture_output_cursor",
    "create_monitor_client",
    "dashboard_html",
    "dashboard_snapshot",
    "discover_available_variables",
    "export_monitor_snapshot",
    "expected_evidence_paths",
    "parse_cfx_out",
    "parse_completed_cfx_out",
    "plot_performance_png",
    "publish_final_evidence",
    "resolve_cfx_mondata_executable",
    "resolve_cfx_mondata_path",
    "resolve_output_start",
    "save_convergence_outputs",
    "select_monitor_variables",
    "serve_dashboard",
    "snapshot_to_payload",
    "start_dashboard_lifecycle",
    "tail_cfx_out",
    "validate_loopback_host",
]
