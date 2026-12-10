"""Immutable records shared by the workspace, control center and subject.

Execution facts belong to request/report records; affair states are judgments.
All times used for scheduling are monotonic seconds, never wall-clock strings.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal
import math

from .data import OperationRef, ReportRef, RequestRef, SubsystemReport


class WorkspaceError(Exception):
    def __init__(self, code: str, message: str = "") -> None:
        self.code = code
        self.message = message or code
        super().__init__(f"{code}: {self.message}")


@dataclass(frozen=True)
class WorkspaceLimits:
    max_inbox_records: int = 4096
    max_inbox_bytes: int = 64 * 1024 * 1024
    max_metadata_records: int = 8192
    max_metadata_bytes: int = 64 * 1024 * 1024
    entry_metadata_bytes: int = 8192
    max_flow_records: int = 8192
    max_flow_bytes: int = 16 * 1024 * 1024
    max_intent_records: int = 8192
    max_intent_bytes: int = 32 * 1024 * 1024
    max_content_records: int = 8192
    max_content_bytes: int = 16 * 1024 * 1024
    max_state_records: int = 2048
    max_state_bytes: int = 8 * 1024 * 1024
    max_run_records: int = 2048
    max_run_bytes: int = 8 * 1024 * 1024
    max_views: int = 8
    max_view_records: int = 1024
    max_view_bytes: int = 2 * 1024 * 1024
    run_end_reserve_bytes: int = 16384
    max_no_progress_retries: int = 2

    def __post_init__(self) -> None:
        for name, value in vars(self).items():
            if type(value) is not int or value < (0 if name == "max_no_progress_retries" else 1):
                raise ValueError(f"{name} must be a valid positive capacity")


@dataclass(frozen=True)
class RunBudget:
    deadline: float
    max_steps: int = 16
    max_calls: int = 16
    max_reads: int = 32
    max_writes: int = 32
    max_context_bytes: int = 32768
    max_assignments: int = 64
    max_proposal_commands: int = 16
    max_repairs: int = 2

    def __post_init__(self) -> None:
        if isinstance(self.deadline, bool) or not isinstance(self.deadline, (int, float)) or not math.isfinite(self.deadline) or self.deadline < 0:
            raise ValueError("deadline must be finite monotonic seconds")
        for name, value in vars(self).items():
            if name != "deadline" and (type(value) is not int or value < (0 if name == "max_repairs" else 1)):
                raise ValueError(f"invalid run budget: {name}")


@dataclass(frozen=True)
class RunTrigger:
    chain_id: str
    kind: str = "entries"
    entry_ids: tuple[str, ...] = ()
    continuation_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class InboxEntry:
    entry_id: str
    source_ref: ReportRef | str
    content: object
    received_at: datetime
    kind: str = "report"
    version: int = 1
    processed: bool = False
    assigned_run: str | None = None
    eligible: bool = True
    deferred_reason: str | None = None
    chain_id: str | None = None
    no_progress_count: int = 0
    acked: bool = False
    ack_attempts: int = 0
    ack_error: str | None = None
    projection: object | None = None

    @property
    def report(self) -> SubsystemReport | None:
        return self.content if isinstance(self.content, SubsystemReport) else None


@dataclass(frozen=True)
class RequestIntent:
    request_ref: RequestRef
    capability: str
    arguments: object
    initiator: str
    context_ref: str | None = None
    source_ref: ReportRef | None = None
    flow_id: str | None = None
    action_id: str | None = None
    chain_id: str | None = None
    status: str = "prepared"
    version: int = 1
    dispatch_count: int = 0
    dispatch_authorizations: tuple[str, ...] = ()
    operation_ref: OperationRef | None = None
    result_ref: ReportRef | None = None
    reply: object | None = None
    error: str | None = None


@dataclass(frozen=True)
class FlowDelivery:
    flow_id: str
    rule_id: str
    rule_version: str
    source_ref: ReportRef
    target_subsystem_id: str
    target_instance_id: str
    capability: str
    request_ref: RequestRef
    action: str = "ingest"
    transform_version: str = "0"
    arguments: object | None = None
    status: str = "pending"
    version: int = 1
    attempts: int = 0
    next_attempt_at: float = 0.0
    result_ref: ReportRef | None = None
    error: str | None = None
    candidates: tuple[object, ...] = ()
    candidates_truncated: bool = False


@dataclass(frozen=True)
class CapacityReservation:
    request_ref: RequestRef
    result_bytes: int
    downstream_count: int = 0
    downstream_bytes: int = 0
    flow_count: int = 0
    flow_bytes: int = 0
    intent_count: int = 0
    intent_bytes: int = 0


@dataclass(frozen=True)
class Affair:
    affair_id: str
    title: str
    understanding: str = ""
    goal: str | None = None
    status: Literal["open", "waiting", "resolved", "abandoned"] = "open"
    completion_basis: str | None = None
    concerns: tuple[str, ...] = ()
    version: int = 1


@dataclass(frozen=True)
class AffairWrite:
    affair_id: str
    title: str
    understanding: str = ""
    goal: str | None = None
    status: Literal["open", "waiting", "resolved", "abandoned"] = "open"
    completion_basis: str | None = None
    concerns: tuple[str, ...] = ()
    expected_version: int | None = None


@dataclass(frozen=True)
class EvidenceLink:
    link_id: str
    entry_id: str
    affair_ids: tuple[str, ...]
    purpose: str = "basis"
    interpretation: str = ""


@dataclass(frozen=True)
class ActivityRecord:
    activity_id: str
    run_id: str
    affair_ids: tuple[str, ...] = ()
    evidence_ids: tuple[str, ...] = ()
    summary: str = ""
    choice: str = "understand"
    unresolved: tuple[str, ...] = ()


@dataclass(frozen=True)
class WorkspacePatch:
    affairs: tuple[AffairWrite, ...] = ()
    activities: tuple[ActivityRecord, ...] = ()
    evidence_links: tuple[EvidenceLink, ...] = ()
    expected_versions: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True)
class ActionDraft:
    activity_id: str
    action_key: str
    target_subsystem_id: str
    capability: str
    arguments: object
    affair_ids: tuple[str, ...] = ()
    expected_versions: tuple[tuple[str, int], ...] = ()
    reason: str = ""
    evidence_ids: tuple[str, ...] = ()
    supersedes_action_id: str | None = None


@dataclass(frozen=True)
class ActionRef:
    action_id: str


@dataclass(frozen=True)
class DispatchContext:
    context_id: str
    action_id: str
    activity_id: str
    affair_ids: tuple[str, ...]
    evidence_ids: tuple[str, ...]


@dataclass(frozen=True)
class ActionIntent:
    action_id: str
    draft: ActionDraft
    originating_run: str
    request_ref: RequestRef
    context_ref: str
    version: int = 1
    status: str = "prepared"
    abandon_reason: str | None = None

    @property
    def ref(self) -> ActionRef:
        return ActionRef(self.action_id)


@dataclass(frozen=True)
class ContinuationCondition:
    kind: Literal["request_terminal", "flow_terminal"]
    ref: RequestRef | str


@dataclass(frozen=True)
class ContinuationSpec:
    continuation_id: str
    affair_ids: tuple[str, ...] = ()
    not_before: float = 0.0
    any_of: tuple[ContinuationCondition, ...] = ()
    reason: str = ""
    chain_id: str = ""


@dataclass(frozen=True)
class ContinuationRecord:
    spec: ContinuationSpec
    originating_run: str
    status: str = "active"
    consumed_by: str | None = None


@dataclass(frozen=True)
class RunRecord:
    run_id: str
    lease: str
    budget: RunBudget
    trigger: RunTrigger
    assigned_entries: tuple[str, ...]
    status: str = "active"
    checkpoints: tuple[str, ...] = ()
    action_ids: tuple[str, ...] = ()
    staged_continuations: tuple[ContinuationSpec, ...] = ()
    read_versions: tuple[tuple[str, int], ...] = ()
    end_reason: str | None = None
    coroutine_exited: bool = False
    reads: int = 0
    writes: int = 0
    calls: int = 0


@dataclass(frozen=True)
class CommandRecord:
    command_id: str
    kind: str
    arguments: object
    originating_run: str
    status: str = "prepared"
    reply: object | None = None


@dataclass(frozen=True)
class ViewLimits:
    max_records: int = 64
    max_bytes: int = 32768


@dataclass(frozen=True)
class WorkspaceQuery:
    kinds: tuple[str, ...] = ("affairs", "activities", "actions", "inbox")
    ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class ViewItem:
    kind: str
    record_id: str
    version: int
    value: object | None
    omitted: bool = False


@dataclass(frozen=True)
class WorkspaceView:
    view_id: str
    run_id: str
    items: tuple[ViewItem, ...]
    cursor: str | None
    total_records: int
    omitted_records: int
    missing_ids: tuple[str, ...] = ()
    truncated: bool = False
    encoded_bytes: int = 0

    @property
    def affairs(self) -> tuple[Affair, ...]:
        return tuple(item.value for item in self.items if item.kind == "affairs" and item.value is not None)

    @property
    def actions(self) -> tuple[ActionIntent, ...]:
        return tuple(item.value for item in self.items if item.kind == "actions" and item.value is not None)

    @property
    def entries(self) -> tuple[InboxEntry, ...]:
        return tuple(item.value for item in self.items if item.kind == "inbox" and item.value is not None)
