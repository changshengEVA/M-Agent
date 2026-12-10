"""Public control center configuration and immutable observation values."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from .data import ReportRef, RequestRef, OperationRef, SubsystemSnapshot


@dataclass(frozen=True)
class DataFlowRule:
    rule_id: str
    target_action: str
    version: int = 1
    source_category: str = "perception"
    target_category: str = "memory"
    trigger: str = "input.received"
    transform: str = "text-v1"
    bindings: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class CenterConfig:
    rules: tuple[DataFlowRule, ...] = (
        DataFlowRule("text-ingest", "ingest"),
        DataFlowRule("text-activate", "retrieve"),
    )
    sampling_interval_ms: int = 100
    source_intervals: tuple[tuple[str, int], ...] = ()
    max_sample_reports: int = 32
    max_ingress_per_tick: int = 64
    max_queries_per_tick: int = 32
    ingress_queue_size: int = 256
    frame_cache_size: int = 32
    max_frame_bytes: int = 262144
    result_cache_size: int = 64
    result_cache_bytes: int = 1048576
    source_stale_ms: int = 500
    ack_retry_ms: int = 200
    query_interval_ms: int = 100
    flow_retry_ms: int = 200
    max_flow_attempts: int = 3
    max_flow_concurrency: int = 16
    flow_wait_ms: int = 100
    startup_timeout_ms: int = 5000
    stop_timeout_ms: int = 5000
    run_timeout_ms: int = 5000
    run_max_steps: int = 16
    run_max_calls: int = 16
    run_max_reads: int = 64
    run_max_writes: int = 32
    run_context_bytes: int = 32768
    run_max_assignments: int = 32
    chain_max_runs: int = 8
    continuation_min_interval_ms: int = 200
    auto_pump: bool = True
    trace_capacity: int = 8192


@dataclass(frozen=True)
class FlowBinding:
    rule: DataFlowRule
    source_id: str
    target_id: str
    target_instance: str
    capability: str


@dataclass(frozen=True)
class GatewayReply:
    subsystem_reply: object = None
    delivery_state: str = "not_applicable"
    request_ref: RequestRef | None = None
    gateway_error: str | None = None
    entry_id: str | None = None


@dataclass(frozen=True)
class SourceObservation:
    subsystem_id: str
    instance_id: str
    state: str
    last_success_at: datetime | None
    snapshot: SubsystemSnapshot | None
    stale: bool = False
    error: str | None = None
    sample_duration_ms: float = 0.0


@dataclass(frozen=True)
class PSSItem:
    kind: str
    subsystem_id: str
    instance_id: str
    object_id: str
    content: object
    observed_at: datetime
    report_ref: ReportRef | None = None
    receipt_state: str = "observed_only"
    source_acked: bool = False
    version: int = 1


@dataclass(frozen=True)
class PSSFrame:
    frame_id: str
    collected_at: datetime
    monotonic: float
    sources: tuple[SourceObservation, ...]
    perception_items: tuple[PSSItem, ...]
    state_items: tuple[PSSItem, ...]
    memory_items: tuple[PSSItem, ...]
    flow_observations: tuple[object, ...]
    truncated: bool = False


@dataclass(frozen=True)
class MemoryActivationView:
    view_id: str
    source_ref: ReportRef
    target_id: str
    result_ref: ReportRef
    items: tuple
    index_version: int
    excluded_count: int
    query_truncated: bool
    report_truncated: bool
    candidate_limited: bool = True
    projection_version: int = 1


@dataclass(frozen=True)
class AttentionRule:
    subsystem_id: str
    operation_ref: OperationRef | None = None
    min_interval_ms: int = 500
    min_progress_delta_ms: int = 1000
    expires_at: datetime | None = None


@dataclass(frozen=True)
class AttentionPatch:
    upsert: tuple[AttentionRule, ...] = ()
    remove: tuple[tuple[str, OperationRef | None], ...] = ()


@dataclass(frozen=True)
class AttentionConfig:
    version: int = 1
    rules: tuple[AttentionRule, ...] = ()


@dataclass(frozen=True)
class CenterStartResult:
    phase: str
    sources: tuple[tuple[str, object], ...] = ()
    error: str | None = None


@dataclass(frozen=True)
class CenterStopResult:
    phase: str
    pending: tuple[str, ...] = ()
    failed_flows: tuple[str, ...] = ()


@dataclass(frozen=True)
class TraceEvent:
    sequence: int
    monotonic: float
    event: str
    refs: tuple[str, ...]
    details: str = ""
