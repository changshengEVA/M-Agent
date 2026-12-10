"""Immutable values exchanged by subsystem interfaces; no scheduling policy."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Generic, Literal, TypeVar

Category = Literal["perception", "execution", "memory"]
CallMode = Literal["receipt", "direct", "background"]
Lifecycle = Literal["registered", "starting", "ready", "stopping", "stopped", "faulted"]
RequestState = Literal["queued", "running", "succeeded", "failed", "cancelled"]
Outcome = Literal["succeeded", "failed", "cancelled"]
T = TypeVar("T")


@dataclass(frozen=True)
class RequestRef:
    subsystem_id: str
    instance_id: str
    request_id: str


@dataclass(frozen=True)
class OperationRef:
    subsystem_id: str
    instance_id: str
    operation_id: str


@dataclass(frozen=True)
class ReportRef:
    subsystem_id: str
    instance_id: str
    report_id: str


@dataclass(frozen=True)
class SchemaRef:
    name: str
    version: str = "0"


@dataclass(frozen=True)
class CapabilityDescriptor:
    name: str
    description: str
    entrypoint: Literal["accept", "call", "submit", "ingest", "retrieve"]
    call_mode: CallMode
    input_schema: SchemaRef
    output_schema: SchemaRef
    supports_cancel: bool = False
    default_wait_ms: int | None = None
    max_wait_ms: int | None = None


@dataclass(frozen=True)
class SubsystemDescriptor:
    subsystem_id: str
    instance_id: str
    category: Category
    capabilities: tuple[CapabilityDescriptor, ...]
    protocol_version: str = "0"


@dataclass(frozen=True)
class Limits:
    max_pending_reports: int = 256
    max_report_bytes: int = 65536
    max_retained_requests: int = 1024
    max_sample_reports: int = 64
    max_inflight_requests: int = 16

    def __post_init__(self) -> None:
        for value in vars(self).values():
            if type(value) is not int or value <= 0:
                raise ValueError("Limits must be positive integers")
        if self.max_report_bytes < 4096:
            raise ValueError("A report budget of at least 4096 bytes is required")
        if self.max_inflight_requests > self.max_retained_requests:
            raise ValueError("Inflight capacity exceeds request retention capacity")


@dataclass(frozen=True)
class ProtocolError:
    code: str
    message: str
    details: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Rejected:
    error: ProtocolError


@dataclass(frozen=True)
class Registered:
    descriptor: SubsystemDescriptor


@dataclass(frozen=True)
class Ready:
    instance_id: str
    effective_limits: Limits


@dataclass(frozen=True)
class Failed:
    error: ProtocolError


@dataclass(frozen=True)
class StopOptions:
    wait_timeout_ms: int
    mode: Literal["drain", "cancel"] = "drain"


@dataclass(frozen=True)
class Stopped:
    pending_report_count: int


@dataclass(frozen=True)
class Incomplete:
    active_request_refs: tuple[RequestRef, ...]
    uncertain_request_refs: tuple[RequestRef, ...]
    error: ProtocolError | None = None


@dataclass(frozen=True)
class WaitOptions:
    wait_timeout_ms: int | None = None


@dataclass(frozen=True)
class CapabilityRequest:
    request_id: str
    capability: str
    arguments: object
    context_ref: str | None = None


# The envelopes share semantics; their arguments are separate schema types.
ExecutionRequest = CapabilityRequest
MemoryWriteRequest = CapabilityRequest
MemoryQuery = CapabilityRequest


@dataclass(frozen=True)
class ResultPayload:
    outcome: Outcome
    value: object | None = None
    failure: ProtocolError | None = None
    effects: object | None = None


@dataclass(frozen=True)
class SubsystemReport:
    report_id: str
    subsystem_id: str
    instance_id: str
    sequence: int
    kind: Literal["input.received", "request.finished", "operation.finished"]
    occurred_at: datetime
    request_id: str
    payload: object
    operation_id: str | None = None

    @property
    def ref(self) -> ReportRef:
        return ReportRef(self.subsystem_id, self.instance_id, self.report_id)


@dataclass(frozen=True)
class Accepted(Generic[T]):
    receipt: T


@dataclass(frozen=True)
class Found(Generic[T]):
    value: T


@dataclass(frozen=True)
class Completed:
    report: SubsystemReport


@dataclass(frozen=True)
class Pending:
    request_ref: RequestRef
    reason: str = "wait_timeout"


@dataclass(frozen=True)
class OperationReceipt:
    request_ref: RequestRef
    operation_ref: OperationRef
    accepted_at: datetime


@dataclass(frozen=True)
class RequestSnapshot:
    request_ref: RequestRef
    capability: str
    context_ref: str | None
    state: RequestState
    knowledge: Literal["known", "unknown"]
    version: int
    observed_at: datetime
    last_confirmed_at: datetime
    accepted_at: datetime
    finished_at: datetime | None
    operation_ref: OperationRef | None
    result_report: SubsystemReport | None
    uncertainty_reason: str | None


@dataclass(frozen=True)
class SpeechProgress:
    stage: Literal["queued", "synthesizing", "playing"]
    observed_at: datetime
    confirmed_played_ms: int | None = None
    total_audio_ms: int | None = None


@dataclass(frozen=True)
class OperationSnapshot:
    request: RequestSnapshot
    operation_ref: OperationRef
    cancel_requested: bool
    cancel_requested_at: datetime | None
    progress: SpeechProgress | None


@dataclass(frozen=True)
class CancelReply:
    status: Literal["accepted", "already_requested", "already_finished", "unsupported"]
    operation_ref: OperationRef
    snapshot: OperationSnapshot


@dataclass(frozen=True)
class SubsystemSnapshot:
    version: int
    observed_at: datetime
    lifecycle: Lifecycle
    accepting_new_requests: bool
    unavailable_reason: str | None
    pending_report_count: int
    reserved_report_count: int
    active_requests: tuple[RequestSnapshot, ...]
    domain_state: object


@dataclass(frozen=True)
class SampleBatch:
    subsystem_id: str
    instance_id: str
    snapshot: SubsystemSnapshot
    reports: tuple[SubsystemReport, ...]
    has_more: bool


@dataclass(frozen=True)
class AckItem:
    report_ref: ReportRef
    status: Literal["acked", "already_acked", "not_found"]


@dataclass(frozen=True)
class AckResult:
    items: tuple[AckItem, ...]


@dataclass(frozen=True)
class InputSource:
    channel: str
    session_id: str
    sender_ref: str | None = None


@dataclass(frozen=True)
class UserTextInput:
    input_id: str
    text: str
    source: InputSource
    occurred_at: datetime | None = None


@dataclass(frozen=True)
class InputReceived:
    input: UserTextInput
    received_at: datetime


@dataclass(frozen=True)
class InputReceipt:
    request_ref: RequestRef
    input_id: str
    report_id: str
    received_at: datetime


@dataclass(frozen=True)
class TimeArguments:
    timezone: str | None = None


@dataclass(frozen=True)
class TimeValue:
    instant_utc: datetime
    local_datetime: datetime
    timezone: str


@dataclass(frozen=True)
class SpeechArguments:
    text: str


@dataclass(frozen=True)
class SpeechValue:
    total_audio_ms: int | None = None


@dataclass(frozen=True)
class SpeechEffects:
    playback_started: bool | None
    playback_completed: bool | None
    output_stopped_confirmed: bool
    confirmed_played_ms: int | None
    cancel_requested: bool
    cancel_requested_at: datetime | None


@dataclass(frozen=True)
class SourceRef:
    source_id: str
    title: str | None = None
    uri: str | None = None
    locator: str | None = None


@dataclass(frozen=True)
class MemoryMaterial:
    material_id: str
    text: str
    source: SourceRef


@dataclass(frozen=True)
class MemoryWriteArguments:
    materials: tuple[MemoryMaterial, ...]


@dataclass(frozen=True)
class MemoryWriteValue:
    material_ids: tuple[str, ...]
    added_material_ids: tuple[str, ...]
    existing_material_ids: tuple[str, ...]
    index_version: int


@dataclass(frozen=True)
class MemoryWriteEffects:
    commit_applied: bool
    added_material_ids: tuple[str, ...] = ()
    index_version: int | None = None


@dataclass(frozen=True)
class RetrievalFilters:
    material_ids: tuple[str, ...] | None = None
    source_ids: tuple[str, ...] | None = None


@dataclass(frozen=True)
class RetrievalArguments:
    query: str
    top_k: int = 5
    filters: RetrievalFilters | None = None


@dataclass(frozen=True)
class ChunkLocation:
    start: int
    end: int


@dataclass(frozen=True)
class RetrievalItem:
    chunk_id: str
    material_id: str
    text: str
    source: SourceRef
    locator: ChunkLocation
    score: float | None = None


@dataclass(frozen=True)
class RetrievalValue:
    query: str
    index_version: int
    items: tuple[RetrievalItem, ...]
    score_kind: str | None = None
    truncated: bool = False
