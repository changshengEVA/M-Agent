"""Short synchronous transactions for one event loop.

Methods validate a prospective state before publishing any records. No method
awaits external work. The gateway alone records execution/confirmation facts;
subject patches can only change judgments, activities and evidence links.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace, fields
from datetime import datetime
from hashlib import sha256
import secrets
import time
import math
from types import MappingProxyType
from typing import Mapping

from ..contracts.data import Completed, OperationReceipt, ReportRef, RequestRef, SubsystemReport
from ..contracts.control import MemoryActivationView
from ..contracts.validation import encode, identifier, validate
from ..contracts.workspace import (
    ActionDraft, ActionIntent, ActionRef, ActivityRecord, Affair, AffairWrite,
    CapacityReservation, CommandRecord, ContinuationRecord, ContinuationSpec,
    DispatchContext, EvidenceLink, FlowDelivery, InboxEntry, RequestIntent,
    RunBudget, RunRecord, RunTrigger, ViewItem, ViewLimits, WorkspaceError,
    WorkspaceLimits, WorkspacePatch, WorkspaceQuery, WorkspaceView,
)


def stable_id(namespace: str, value: object) -> str:
    return f"{namespace}-{sha256(encode(value)).hexdigest()[:32]}"


def _size(value: object) -> int:
    try:
        return len(encode(value))
    except (TypeError, ValueError) as exc:
        raise WorkspaceError("invalid_value", str(exc)) from exc


def _valid_id(value: object) -> None:
    try:
        identifier(value)
    except ValueError as exc:
        raise WorkspaceError("invalid_id", str(exc)) from exc


def _metadata_text(value: object, label: str, max_bytes: int = 512, *, optional: bool = True) -> None:
    if value is None and optional:
        return
    if type(value) is not str or len(value.encode("utf-8")) > max_bytes:
        raise WorkspaceError("metadata_too_large", f"{label} must be text of at most {max_bytes} UTF-8 bytes")


class WorkspaceStore:
    """Authority-separated storage with immutable copies at public read edges."""

    _names = ("inbox", "requests", "flows", "reservations", "affairs", "activities",
              "evidence_links", "actions", "contexts", "runs", "continuations", "commands")

    def __init__(self, limits: WorkspaceLimits | None = None, monotonic=None) -> None:
        self.limits = limits or WorkspaceLimits()
        self.monotonic = monotonic or time.monotonic
        for name in self._names:
            setattr(self, "_" + name, {})
        self._report_index: dict[ReportRef, str] = {}
        self._state_index: dict[str, str] = {}
        self._action_index: dict[tuple[str, str], str] = {}
        self._active_run: str | None = None
        self._run_sequence = 0
        self._checkpoint_sequence = 0
        self._view_sequence = 0
        self._views: dict[str, tuple[str, tuple[ViewItem, ...], tuple[str, ...]]] = {}
        self._command_reply_reservations: dict[str, int] = {}

    def _public(self, name: str) -> Mapping:
        return MappingProxyType(deepcopy(getattr(self, "_" + name)))

    @property
    def inbox(self): return self._public("inbox")
    @property
    def requests(self): return self._public("requests")
    @property
    def flows(self): return self._public("flows")
    @property
    def reservations(self): return self._public("reservations")
    @property
    def affairs(self): return self._public("affairs")
    @property
    def activities(self): return self._public("activities")
    @property
    def evidence_links(self): return self._public("evidence_links")
    @property
    def actions(self): return self._public("actions")
    @property
    def contexts(self): return self._public("contexts")
    @property
    def runs(self): return self._public("runs")
    @property
    def continuations(self): return self._public("continuations")
    @property
    def commands(self): return self._public("commands")
    @property
    def active_run(self) -> RunRecord | None:
        return deepcopy(self._runs.get(self._active_run))

    def bind_clock(self, monotonic) -> None:
        """Bind the host clock before scheduling any run; deadlines are not portable."""
        if not callable(monotonic):
            raise WorkspaceError("invalid_clock")
        if self._runs and monotonic != self.monotonic:
            raise WorkspaceError("clock_conflict", "existing run deadlines belong to their original clock")
        self.monotonic = monotonic

    def _prospective(self, **updates) -> dict:
        return {name: updates.get(name, getattr(self, "_" + name)) for name in self._names}

    def _usage(self, state: dict) -> dict[str, tuple[int, int]]:
        reservations = tuple(state["reservations"].values())
        reports = [entry for entry in state["inbox"].values() if entry.kind == "report"]
        states = [entry for entry in state["inbox"].values() if entry.kind != "report"]
        contents = tuple(state["affairs"].values()) + tuple(state["activities"].values()) + tuple(state["evidence_links"].values()) + tuple(state["continuations"].values())
        intents = tuple(state["requests"].values()) + tuple(state["actions"].values()) + tuple(state["contexts"].values()) + tuple(state["commands"].values())
        metadata_count = len(state["inbox"]) + sum(1 + r.downstream_count for r in reservations)
        for entry in state["inbox"].values():
            self._check_entry_metadata(entry)
        report_map = {entry.source_ref: entry.report for entry in reports}
        for flow in state["flows"].values():
            if flow.candidates:
                owner = report_map.get(flow.result_ref)
                report_items = getattr(getattr(getattr(owner, "payload", None), "value", None), "items", ())
                if type(flow.candidates) is not tuple or any(item not in report_items for item in flow.candidates):
                    raise WorkspaceError("invalid_projection", "flow candidates must reference their retained result")
        # Metadata headroom belongs to its record and cannot be used by content.
        return {
            "inbox": (len(reports) + sum(1 + r.downstream_count for r in reservations),
                      sum(_size(e.content) for e in reports) + sum(r.result_bytes + r.downstream_bytes for r in reservations)),
            "metadata": (metadata_count, metadata_count * self.limits.entry_metadata_bytes),
            "state": (len(states), sum(_size(e) + 512 for e in states)),
            "flow": (len(state["flows"]) + sum(r.flow_count for r in reservations),
                     sum(self._flow_size(f) for f in state["flows"].values()) + sum(r.flow_bytes for r in reservations)),
            "intent": (len(intents) + sum(r.intent_count for r in reservations),
                       sum(self._intent_size(i) for i in intents) + sum(r.intent_bytes for r in reservations) + sum(self._command_reply_reservations.values())),
            "content": (len(contents), sum(_size(c) for c in contents)),
            "run": (len(state["runs"]), sum(max(_size(r), self.limits.run_end_reserve_bytes) for r in state["runs"].values())),
        }

    def _check_entry_metadata(self, entry: InboxEntry) -> None:
        projection = entry.projection
        if isinstance(projection, MemoryActivationView):
            report_items = getattr(getattr(getattr(entry.report, "payload", None), "value", None), "items", ())
            if any(item not in report_items for item in projection.items):
                raise WorkspaceError("invalid_projection", "candidate bodies must reference this immutable report")
            projection = replace(projection, items=tuple((item.chunk_id, item.material_id) for item in projection.items))
        metadata = replace(entry, content=None, projection=projection)
        fixed = replace(metadata, processed=False, assigned_run=None, deferred_reason=None,
                        version=1, no_progress_count=0, acked=False, ack_attempts=0, ack_error=None)
        # Reasons (512 bytes each), assignment identity and counters keep their
        # own space even when an initial candidate projection is large.
        if max(_size(metadata), _size(fixed) + 1280) > self.limits.entry_metadata_bytes:
            raise WorkspaceError("metadata_too_large", "entry metadata exceeds its separately reserved slot")

    @staticmethod
    def _flow_size(flow: FlowDelivery) -> int:
        # Candidate bodies are immutable report-owned facts. A flow only owns
        # its bounded index of those facts, not another reliable payload copy.
        refs = tuple((getattr(item, "chunk_id", stable_id("candidate", item)),
                      getattr(item, "material_id", "")) for item in flow.candidates)
        fixed = replace(flow, status="pending", version=1, attempts=0, next_attempt_at=0.0,
                        result_ref=None, error=None, candidates=(), candidates_truncated=False)
        metadata = (flow.status, flow.version, flow.attempts, flow.next_attempt_at,
                    flow.result_ref, flow.error, refs, flow.candidates_truncated)
        return _size(fixed) + max(2048, _size(metadata))

    @classmethod
    def _intent_size(cls, item) -> int:
        if isinstance(item, RequestIntent):
            metadata = (item.status, item.version, item.dispatch_count, item.dispatch_authorizations,
                        item.operation_ref, item.result_ref, item.reply, item.error)
            return _size(cls._request_fixed(item)) + max(2048, _size(metadata))
        if isinstance(item, ActionIntent):
            fixed = replace(item, status="prepared", version=1, abandon_reason=None)
            return _size(fixed) + max(2048, _size((item.status, item.version, item.abandon_reason)))
        return _size(item) + 2048

    def capacity_usage(self) -> Mapping:
        return MappingProxyType(self._usage(self._prospective()))

    def _check_capacity(self, state: dict) -> None:
        for name, (count, size) in self._usage(state).items():
            if count > getattr(self.limits, f"max_{name}_records") or size > getattr(self.limits, f"max_{name}_bytes"):
                raise WorkspaceError("capacity_exceeded", f"{name}: {count} records, {size} UTF-8 bytes")

    @staticmethod
    def _request_fixed(intent: RequestIntent) -> tuple:
        return (intent.request_ref, intent.capability, intent.arguments, intent.initiator,
                intent.context_ref, intent.source_ref, intent.flow_id, intent.action_id, intent.chain_id)

    def reserve_intent(self, intent: RequestIntent, result_bytes: int, *,
                       downstream_count: int = 0, downstream_bytes: int = 0,
                       flow_count: int = 0, flow_bytes: int = 0,
                       intent_count: int = 0, intent_bytes: int = 0) -> RequestIntent:
        if not isinstance(intent, RequestIntent):
            raise WorkspaceError("invalid_intent")
        for part in (intent.request_ref.subsystem_id, intent.request_ref.instance_id, intent.request_ref.request_id, intent.capability, intent.initiator):
            _valid_id(part)
        existing = self._requests.get(intent.request_ref)
        if existing:
            if self._request_fixed(existing) != self._request_fixed(intent):
                raise WorkspaceError("identity_conflict", "request parameters are immutable")
            if existing.status != "rejected" or intent.request_ref in self._reservations:
                return deepcopy(existing)
            # A confirmed rejection releases its slot. Retrying the same fixed
            # request must obtain a fresh slot before returning dispatch rights.
            intent = existing
        values = (result_bytes, downstream_count, downstream_bytes, flow_count, flow_bytes, intent_count, intent_bytes)
        if any(type(v) is not int or v < 0 for v in values) or result_bytes == 0:
            raise WorkspaceError("invalid_reservation")
        reservations = dict(self._reservations)
        reservations[intent.request_ref] = CapacityReservation(intent.request_ref, *values)
        requests = dict(self._requests)
        requests[intent.request_ref] = deepcopy(intent)
        self._check_capacity(self._prospective(requests=requests, reservations=reservations))
        self._requests, self._reservations = requests, reservations
        return deepcopy(intent)

    def release_reservation(self, request_ref: RequestRef) -> None:
        request = self._requests.get(request_ref)
        if request and request.status not in ("prepared", "rejected", "not_dispatched", "abandoned", "terminal"):
            raise WorkspaceError("request_unresolved", "possibly accepted work retains its result reservation")
        self._reservations.pop(request_ref, None)

    def receive_report(self, report: SubsystemReport, received_at: datetime, *,
                       flows: tuple[FlowDelivery, ...] = (), flow_result_bytes: Mapping | None = None,
                       flow_intents: tuple[RequestIntent, ...] = (), eligible: bool = True,
                       chain_id: str | None = None, projection: object | None = None) -> InboxEntry:
        """Own the report and every downstream obligation before any source ack."""
        try:
            validate(report, SubsystemReport)
            validate(received_at, datetime)
        except ValueError as exc:
            raise WorkspaceError("invalid_report", str(exc)) from exc
        known_id = self._report_index.get(report.ref)
        if known_id:
            existing = self._inbox[known_id]
            if existing.content != report:
                raise WorkspaceError("identity_conflict", "same ReportRef carries different content")
            return deepcopy(existing)
        request_ref = RequestRef(report.subsystem_id, report.instance_id, report.request_id)
        original_reservation = self._reservations.get(request_ref)
        if original_reservation and _size(report) > original_reservation.result_bytes:
            raise WorkspaceError("report_too_large", "result exceeds its reserved source limit")
        if original_reservation and (original_reservation.downstream_count or original_reservation.flow_count):
            if len(flows) != original_reservation.downstream_count or len(flows) != original_reservation.flow_count:
                raise WorkspaceError("incomplete_obligations", "the source bundle must retain every reserved downstream")
        requests, reservations, flow_records = dict(self._requests), dict(self._reservations), dict(self._flows)
        reservations.pop(request_ref, None)
        sizes = flow_result_bytes or {}
        flow_intent_map = {i.request_ref: i for i in flow_intents}
        if len(flow_intent_map) != len(flow_intents):
            raise WorkspaceError("identity_conflict", "duplicate downstream request")
        seen_flows = set()
        for flow in flows:
            if flow.flow_id in seen_flows or flow.source_ref != report.ref or flow.flow_id in flow_records:
                raise WorkspaceError("identity_conflict", "invalid or duplicate flow")
            seen_flows.add(flow.flow_id)
            _valid_id(flow.flow_id)
            result_size = sizes.get(flow.flow_id, sizes.get(flow.request_ref))
            if type(result_size) is not int or result_size <= 0:
                raise WorkspaceError("invalid_reservation", "each downstream requires its own result capacity")
            if flow.request_ref in requests or flow.request_ref in reservations:
                raise WorkspaceError("identity_conflict", "downstream request already belongs to other work")
            flow_records[flow.flow_id] = deepcopy(flow)
            reservations[flow.request_ref] = CapacityReservation(flow.request_ref, result_size)
            downstream = flow_intent_map.get(flow.request_ref)
            if downstream is not None:
                if downstream.flow_id != flow.flow_id or downstream.source_ref != report.ref:
                    raise WorkspaceError("invalid_reference", "downstream request does not match flow")
                requests[flow.request_ref] = deepcopy(downstream)
        if set(flow_intent_map) - {flow.request_ref for flow in flows}:
            raise WorkspaceError("invalid_reference", "orphan downstream request")
        known_request = requests.get(request_ref)
        if known_request:
            if known_request.operation_ref and report.operation_id != known_request.operation_ref.operation_id:
                raise WorkspaceError("invalid_reference", "report operation differs from accepted operation")
            known_request = replace(known_request, result_ref=report.ref, status="terminal", version=known_request.version + 1)
            requests[request_ref] = known_request
            chain_id = chain_id or known_request.chain_id
            if known_request.flow_id:
                flow = flow_records[known_request.flow_id]
                outcome = getattr(report.payload, "outcome", "succeeded")
                flow_records[flow.flow_id] = replace(flow, result_ref=report.ref, status=outcome, version=flow.version + 1)
        entry_id = stable_id("entry", report.ref)
        entry = InboxEntry(entry_id, report.ref, deepcopy(report), received_at, eligible=eligible, chain_id=chain_id,
                           projection=deepcopy(projection))
        if known_request and known_request.flow_id and projection is not None:
            flow = flow_records[known_request.flow_id]
            flow_records[flow.flow_id] = replace(flow, candidates=tuple(getattr(projection, "items", getattr(projection, "candidates", ()))),
                                                candidates_truncated=bool(getattr(projection, "truncated", False)))
        inbox = dict(self._inbox)
        inbox[entry_id] = entry
        self._check_capacity(self._prospective(inbox=inbox, requests=requests, reservations=reservations, flows=flow_records))
        self._inbox, self._requests, self._reservations, self._flows = inbox, requests, reservations, flow_records
        self._report_index[report.ref] = entry_id
        return deepcopy(entry)

    def register_flow_intent(self, intent: RequestIntent) -> RequestIntent:
        """Fix converted arguments while reusing the result slot owned by its flow."""
        old = self._requests.get(intent.request_ref)
        if old:
            if self._request_fixed(old) != self._request_fixed(intent):
                raise WorkspaceError("identity_conflict")
            return deepcopy(old)
        flow = self._flows.get(intent.flow_id)
        if not flow or flow.request_ref != intent.request_ref or intent.request_ref not in self._reservations:
            raise WorkspaceError("invalid_reference", "flow and reservation are required")
        requests = dict(self._requests)
        requests[intent.request_ref] = deepcopy(intent)
        self._check_capacity(self._prospective(requests=requests))
        self._requests = requests
        return deepcopy(intent)

    def receive_state(self, observation_id: str, content: object, received_at: datetime, *,
                      eligible: bool = True, chain_id: str | None = None) -> InboxEntry:
        _valid_id(observation_id)
        known = self._state_index.get(observation_id)
        if known:
            old = self._inbox[known]
            if old.content != content:
                raise WorkspaceError("identity_conflict", "observation identity has changed")
            return deepcopy(old)
        entry = InboxEntry(stable_id("state", observation_id), observation_id, deepcopy(content), received_at,
                           kind="state", eligible=eligible, chain_id=chain_id)
        inbox = dict(self._inbox)
        inbox[entry.entry_id] = entry
        self._check_capacity(self._prospective(inbox=inbox))
        self._inbox = inbox
        self._state_index[observation_id] = entry.entry_id
        return deepcopy(entry)

    def entry_for_report(self, ref: ReportRef) -> InboxEntry | None:
        return deepcopy(self._inbox.get(self._report_index.get(ref)))

    entry_for = entry_for_report

    def record_ack(self, report_ref: ReportRef, status: str, error: str | None = None) -> InboxEntry:
        _metadata_text(error, "ack error")
        entry = self.entry_for_report(report_ref)
        if entry is None:
            raise WorkspaceError("not_received", "source cannot be acknowledged before receipt")
        entry = replace(entry, acked=entry.acked or status in ("acked", "already_acked"),
                        ack_attempts=entry.ack_attempts + 1, ack_error=error,
                        version=entry.version + 1)
        self._check_entry_metadata(entry)
        self._inbox[entry.entry_id] = entry
        return deepcopy(entry)

    def set_eligibility(self, entry_id: str, eligible: bool, reason: str | None = None) -> InboxEntry:
        _metadata_text(reason, "eligibility reason")
        if type(eligible) is not bool:
            raise WorkspaceError("invalid_eligibility")
        entry = self._inbox.get(entry_id)
        if not entry:
            raise WorkspaceError("not_found")
        entry = replace(entry, eligible=eligible, deferred_reason=reason, version=entry.version + 1)
        self._check_entry_metadata(entry)
        self._inbox[entry_id] = entry
        return deepcopy(entry)

    def record_dispatch(self, request_ref: RequestRef, authorization: str = "host") -> RequestIntent:
        _metadata_text(authorization, "dispatch authorization", 256, optional=False)
        intent = self._requests.get(request_ref)
        if not intent:
            raise WorkspaceError("not_prepared")
        if intent.status in ("terminal", "abandoned", "accepted"):
            return deepcopy(intent)
        if request_ref not in self._reservations:
            raise WorkspaceError("missing_reservation")
        intent = replace(intent, status="dispatching", dispatch_count=intent.dispatch_count + 1,
                         dispatch_authorizations=intent.dispatch_authorizations + (authorization,), version=intent.version + 1)
        requests = dict(self._requests)
        requests[request_ref] = intent
        self._check_capacity(self._prospective(requests=requests))
        self._requests = requests
        return deepcopy(intent)

    def record_reply(self, request_ref: RequestRef, reply: object = None, *, status: str | None = None,
                     operation_ref=None, error: str | None = None, release: bool = False) -> RequestIntent:
        _metadata_text(error, "request error")
        _metadata_text(status, "request status", 64)
        intent = self._requests.get(request_ref)
        if not intent:
            raise WorkspaceError("not_prepared")
        actual_reply = getattr(reply, "receipt", getattr(reply, "value", reply))
        stored_reply = reply
        if isinstance(actual_reply, OperationReceipt):
            operation_ref = actual_reply.operation_ref
            status = status or "accepted"
        if isinstance(reply, Completed):
            # Reliable content has exactly one owner: receive_report.
            stored_reply = reply.report.ref
            status = status or ("terminal" if self.entry_for_report(reply.report.ref) else "unknown")
        if operation_ref and (operation_ref.subsystem_id, operation_ref.instance_id) != (request_ref.subsystem_id, request_ref.instance_id):
            raise WorkspaceError("invalid_reference")
        if intent.operation_ref and operation_ref and intent.operation_ref != operation_ref:
            raise WorkspaceError("identity_conflict", "an accepted request cannot change its operation")
        intent = replace(intent, reply=deepcopy(stored_reply) if stored_reply is not None else intent.reply,
                         status="terminal" if intent.result_ref else status or "unknown",
                         operation_ref=operation_ref or intent.operation_ref, error=error, version=intent.version + 1)
        if release and intent.status not in ("rejected", "not_dispatched", "terminal", "abandoned"):
            raise WorkspaceError("request_unresolved")
        requests, reservations = dict(self._requests), dict(self._reservations)
        requests[request_ref] = intent
        if release:
            reservations.pop(request_ref, None)
        self._check_capacity(self._prospective(requests=requests, reservations=reservations))
        self._requests, self._reservations = requests, reservations
        return deepcopy(intent)

    def update_flow(self, flow_id: str, **changes) -> FlowDelivery:
        _metadata_text(changes.get("error"), "flow error")
        _metadata_text(changes.get("status"), "flow status", 64)
        flow = self._flows.get(flow_id)
        if not flow:
            raise WorkspaceError("not_found")
        allowed = {"arguments", "status", "attempts", "next_attempt_at", "result_ref", "error", "candidates", "candidates_truncated"}
        if set(changes) - allowed:
            raise WorkspaceError("immutable_field")
        if flow.arguments is not None and "arguments" in changes and changes["arguments"] != flow.arguments:
            raise WorkspaceError("identity_conflict", "converted parameters are fixed")
        updated = replace(flow, **deepcopy(changes), version=flow.version + 1)
        records = dict(self._flows)
        records[flow_id] = updated
        self._check_capacity(self._prospective(flows=records))
        self._flows = records
        return deepcopy(updated)

    record_flow = update_flow

    def pending_entries(self, limit: int = 64, *, chain_id: str | None = None) -> tuple[InboxEntry, ...]:
        if type(limit) is not int or limit <= 0 or limit > self.limits.max_inbox_records + self.limits.max_state_records:
            raise WorkspaceError("invalid_limit")
        result = []
        for entry in self._inbox.values():
            if entry.eligible and not entry.processed and entry.assigned_run is None and (chain_id is None or entry.chain_id == chain_id):
                result.append(deepcopy(entry))
                if len(result) >= limit:
                    break
        return tuple(result)

    def check_lease(self, run_id: str, lease: str) -> RunRecord:
        run = self._runs.get(run_id)
        if run is None or not secrets.compare_digest(run.lease, lease) or run.status != "active" or self._active_run != run_id:
            raise WorkspaceError("invalid_lease", "run has no current write or call authority")
        if self.monotonic() >= run.budget.deadline:
            raise WorkspaceError("lease_expired")
        return deepcopy(run)

    def consume_budget(self, run_id: str, lease: str, kind: str, amount: int = 1) -> RunRecord:
        run = self.check_lease(run_id, lease)
        if kind not in ("reads", "writes", "calls") or type(amount) is not int or amount <= 0:
            raise WorkspaceError("invalid_budget")
        limit = getattr(run.budget, "max_" + kind)
        if getattr(run, kind) + amount > limit:
            raise WorkspaceError("budget_exceeded", kind)
        run = replace(run, **{kind: getattr(run, kind) + amount})
        self._runs[run_id] = run
        return deepcopy(run)

    consume = consume_budget

    def claim_run(self, entry_ids: tuple[str, ...] = (), budget: RunBudget | None = None,
                  trigger: RunTrigger | None = None, continuation_ids: tuple[str, ...] = ()) -> RunRecord | None:
        if self._active_run is not None:
            return None
        if budget is None or trigger is None:
            raise WorkspaceError("invalid_run", "budget and trigger are mandatory")
        if self.monotonic() >= budget.deadline:
            raise WorkspaceError("lease_expired")
        if len(set(entry_ids)) != len(entry_ids) or len(entry_ids) > budget.max_assignments:
            raise WorkspaceError("invalid_assignment")
        if not entry_ids and not continuation_ids and trigger.kind != "host":
            return None
        inbox, continuations = dict(self._inbox), dict(self._continuations)
        self._run_sequence += 1
        run_id = f"run-{self._run_sequence}"
        for entry_id in entry_ids:
            entry = inbox.get(entry_id)
            resumed = (entry is not None and entry.deferred_reason in continuation_ids
                       and entry.chain_id == trigger.chain_id)
            if not entry or (not entry.eligible and not resumed) or entry.processed or entry.assigned_run is not None:
                raise WorkspaceError("assignment_conflict", entry_id)
            inbox[entry_id] = replace(entry, assigned_run=run_id, version=entry.version + 1)
        if len(set(continuation_ids)) != len(continuation_ids):
            raise WorkspaceError("invalid_continuation")
        for continuation_id in continuation_ids:
            item = continuations.get(continuation_id)
            if not item or item.status != "active":
                raise WorkspaceError("continuation_consumed")
            if item.spec.not_before > self.monotonic():
                raise WorkspaceError("continuation_not_due")
            continuations[continuation_id] = replace(item, status="consumed", consumed_by=run_id)
        run = RunRecord(run_id, secrets.token_urlsafe(32), budget, trigger, tuple(entry_ids))
        runs = dict(self._runs)
        runs[run_id] = run
        self._check_capacity(self._prospective(inbox=inbox, runs=runs, continuations=continuations))
        self._inbox, self._runs, self._continuations = inbox, runs, continuations
        self._active_run = run_id
        return deepcopy(run)

    def append_assignment(self, run_id: str, lease: str, entry_ids: tuple[str, ...]) -> tuple[tuple[str, ...], tuple[tuple[str, str], ...]]:
        run = self.check_lease(run_id, lease)
        assigned, refused = list(run.assigned_entries), []
        inbox = dict(self._inbox)
        for entry_id in entry_ids:
            entry = inbox.get(entry_id)
            if entry_id in assigned:
                continue
            if not entry or entry.processed or entry.assigned_run is not None:
                refused.append((entry_id, "not_assignable"))
            elif len(assigned) >= run.budget.max_assignments:
                refused.append((entry_id, "assignment_limit"))
            else:
                inbox[entry_id] = replace(entry, assigned_run=run_id, version=entry.version + 1)
                assigned.append(entry_id)
        self._inbox = inbox
        self._runs[run_id] = replace(run, assigned_entries=tuple(assigned))
        return tuple(e for e in entry_ids if e in assigned), tuple(refused)

    def _validate_patch(self, run: RunRecord, patch: WorkspacePatch) -> dict:
        if type(patch) is not WorkspacePatch:
            raise WorkspaceError("invalid_patch")
        try:
            validate(patch, WorkspacePatch)
        except ValueError as exc:
            raise WorkspaceError("invalid_patch", str(exc)) from exc
        affairs, activities, links = dict(self._affairs), dict(self._activities), dict(self._evidence_links)
        for affair_id, version in patch.expected_versions:
            if affair_id not in affairs or affairs[affair_id].version != version:
                raise WorkspaceError("version_conflict", affair_id)
        modified = set()
        for write in patch.affairs:
            _valid_id(write.affair_id)
            if write.affair_id in modified or not write.title.strip():
                raise WorkspaceError("invalid_patch", "duplicate affair or blank title")
            modified.add(write.affair_id)
            old = affairs.get(write.affair_id)
            if (old is None and write.expected_version is not None) or (old is not None and old.version != write.expected_version):
                raise WorkspaceError("version_conflict", write.affair_id)
            if write.status in ("resolved", "abandoned") and not write.completion_basis:
                raise WorkspaceError("missing_judgment", "terminal affairs require an explicit reason")
            if old and old.status in ("resolved", "abandoned") and write.status in ("open", "waiting"):
                if not any(write.affair_id in activity.affair_ids for activity in patch.activities):
                    raise WorkspaceError("missing_activity", "reopening an affair requires a new activity")
            values = {f.name: getattr(write, f.name) for f in fields(write) if f.name != "expected_version"}
            affairs[write.affair_id] = Affair(**values, version=1 if old is None else old.version + 1)
        for activity in patch.activities:
            _valid_id(activity.activity_id)
            if activity.activity_id in activities:
                raise WorkspaceError("identity_conflict", activity.activity_id)
            if activity.run_id != run.run_id:
                raise WorkspaceError("invalid_reference", "activity must belong to its real run")
            if any(affair_id not in affairs for affair_id in activity.affair_ids) or any(e not in self._inbox for e in activity.evidence_ids):
                raise WorkspaceError("invalid_reference", "activity refers to unsaved evidence or affair")
            activities[activity.activity_id] = deepcopy(activity)
        for link in patch.evidence_links:
            _valid_id(link.link_id)
            if link.link_id in links:
                raise WorkspaceError("identity_conflict", link.link_id)
            if link.entry_id not in self._inbox or not link.affair_ids or any(a not in affairs for a in link.affair_ids):
                raise WorkspaceError("invalid_reference", "evidence link refers to unsaved records")
            links[link.link_id] = deepcopy(link)
        state = self._prospective(affairs=affairs, activities=activities, evidence_links=links)
        self._check_capacity(state)
        return state

    def save_workspace(self, run_id: str, lease: str, patch: WorkspacePatch) -> tuple[tuple[str, int], ...]:
        run = self.check_lease(run_id, lease)
        state = self._validate_patch(run, patch)
        if run.writes >= run.budget.max_writes:
            raise WorkspaceError("budget_exceeded", "writes")
        self._checkpoint_sequence += 1
        updated = replace(run, checkpoints=run.checkpoints + (f"checkpoint-{self._checkpoint_sequence}",), writes=run.writes + 1)
        runs = dict(self._runs)
        runs[run_id] = updated
        state["runs"] = runs
        self._check_capacity(state)
        self._affairs, self._activities, self._evidence_links, self._runs = state["affairs"], state["activities"], state["evidence_links"], runs
        return tuple((w.affair_id, self._affairs[w.affair_id].version) for w in patch.affairs)

    def prepare_action(self, run_id: str, lease: str, draft: ActionDraft,
                       intent: RequestIntent, result_bytes: int) -> ActionIntent:
        run = self.check_lease(run_id, lease)
        if type(draft) is not ActionDraft:
            raise WorkspaceError("invalid_action")
        try:
            validate(draft, ActionDraft)
        except ValueError as exc:
            raise WorkspaceError("invalid_action", str(exc)) from exc
        _valid_id(draft.action_key)
        key = (draft.activity_id, draft.action_key)
        old_id = self._action_index.get(key)
        if old_id:
            old = self._actions[old_id]
            if old.draft != draft:
                raise WorkspaceError("identity_conflict", "action key cannot change its fixed content")
            return deepcopy(old)
        activity = self._activities.get(draft.activity_id)
        if not activity:
            raise WorkspaceError("invalid_reference", "save the activity before preparing its action")
        if any(a not in self._affairs for a in draft.affair_ids) or any(e not in self._inbox for e in draft.evidence_ids):
            raise WorkspaceError("invalid_reference", "action evidence and affairs must already be owned")
        expected = dict(draft.expected_versions)
        if len(expected) != len(draft.expected_versions) or any(a not in expected for a in draft.affair_ids):
            raise WorkspaceError("missing_version", "each associated affair requires its expected version")
        for affair_id, version in draft.expected_versions:
            if affair_id not in self._affairs or self._affairs[affair_id].version != version:
                raise WorkspaceError("version_conflict", affair_id)
        if draft.supersedes_action_id and draft.supersedes_action_id not in self._actions:
            raise WorkspaceError("invalid_reference")
        if intent.request_ref in self._requests or type(result_bytes) is not int or result_bytes <= 0:
            raise WorkspaceError("invalid_intent")
        if intent.capability != draft.capability or intent.arguments != draft.arguments or intent.request_ref.subsystem_id != draft.target_subsystem_id:
            raise WorkspaceError("invalid_intent", "request does not represent the fixed action")
        action_id = stable_id("action", key)
        context_id = stable_id("context", key)
        if intent.action_id not in (None, action_id) or intent.context_ref not in (None, context_id):
            raise WorkspaceError("invalid_reference")
        intent = replace(intent, action_id=action_id, context_ref=context_id, initiator=run_id, chain_id=run.trigger.chain_id)
        action = ActionIntent(action_id, deepcopy(draft), run_id, intent.request_ref, context_id)
        context = DispatchContext(context_id, action_id, draft.activity_id, draft.affair_ids, draft.evidence_ids)
        actions, contexts, requests, reservations, runs = map(dict, (self._actions, self._contexts, self._requests, self._reservations, self._runs))
        actions[action_id], contexts[context_id], requests[intent.request_ref] = action, context, deepcopy(intent)
        reservations[intent.request_ref] = CapacityReservation(intent.request_ref, result_bytes)
        runs[run_id] = replace(run, action_ids=run.action_ids + (action_id,))
        self._check_capacity(self._prospective(actions=actions, contexts=contexts, requests=requests, reservations=reservations, runs=runs))
        self._actions, self._contexts, self._requests, self._reservations, self._runs = actions, contexts, requests, reservations, runs
        self._action_index[key] = action_id
        return deepcopy(action)

    def get_action(self, action_ref: ActionRef | str) -> ActionIntent:
        action_id = action_ref.action_id if isinstance(action_ref, ActionRef) else action_ref
        if action_id not in self._actions:
            raise WorkspaceError("not_found")
        return deepcopy(self._actions[action_id])

    def abandon_action(self, run_id: str, lease: str, action_ref: ActionRef | str, expected_version: int, reason: str) -> ActionIntent:
        self.check_lease(run_id, lease)
        _metadata_text(reason, "abandon reason", optional=False)
        action = self.get_action(action_ref)
        if action.version != expected_version:
            raise WorkspaceError("version_conflict")
        request = self._requests[action.request_ref]
        if action.status != "prepared" or request.status != "prepared" or request.dispatch_count:
            raise WorkspaceError("possibly_dispatched", "query or cancel the original request")
        if not reason.strip():
            raise WorkspaceError("missing_reason")
        action = replace(action, status="abandoned", abandon_reason=reason, version=action.version + 1)
        actions, requests, reservations = dict(self._actions), dict(self._requests), dict(self._reservations)
        actions[action.action_id] = action
        requests[request.request_ref] = replace(request, status="abandoned", version=request.version + 1)
        reservations.pop(request.request_ref, None)
        self._check_capacity(self._prospective(actions=actions, requests=requests, reservations=reservations))
        self._actions, self._requests, self._reservations = actions, requests, reservations
        return deepcopy(action)

    def _validate_continuation(self, run: RunRecord, spec: ContinuationSpec, affairs=None) -> ContinuationSpec:
        if type(spec) is not ContinuationSpec:
            raise WorkspaceError("invalid_continuation")
        _valid_id(spec.continuation_id)
        if isinstance(spec.not_before, bool) or not isinstance(spec.not_before, (int, float)) or not math.isfinite(spec.not_before) or spec.not_before < 0:
            raise WorkspaceError("invalid_continuation")
        if len(spec.any_of) > 16 or len(spec.affair_ids) > 64:
            raise WorkspaceError("invalid_continuation", "condition set is not bounded")
        if any(a not in (affairs if affairs is not None else self._affairs) for a in spec.affair_ids):
            raise WorkspaceError("invalid_reference")
        for condition in spec.any_of:
            if condition.kind == "request_terminal" and condition.ref not in self._requests:
                raise WorkspaceError("invalid_reference", "unknown request condition")
            elif condition.kind == "flow_terminal" and condition.ref not in self._flows:
                raise WorkspaceError("invalid_reference", "unknown flow condition")
            elif condition.kind not in ("request_terminal", "flow_terminal"):
                raise WorkspaceError("invalid_condition")
        if spec.chain_id and spec.chain_id != run.trigger.chain_id:
            raise WorkspaceError("invalid_chain", "continuation cannot reset its trigger chain")
        return replace(spec, chain_id=run.trigger.chain_id)

    def stage_continuation(self, run_id: str, lease: str, spec: ContinuationSpec) -> ContinuationSpec:
        run = self.check_lease(run_id, lease)
        spec = self._validate_continuation(run, spec)
        old = next((s for s in run.staged_continuations if s.continuation_id == spec.continuation_id), None)
        if old:
            if old != spec:
                raise WorkspaceError("identity_conflict")
            return deepcopy(old)
        if spec.continuation_id in self._continuations:
            raise WorkspaceError("identity_conflict", "continuation identity already committed")
        if len(run.staged_continuations) >= 16:
            raise WorkspaceError("continuation_limit")
        runs = dict(self._runs)
        runs[run_id] = replace(run, staged_continuations=run.staged_continuations + (spec,))
        self._check_capacity(self._prospective(runs=runs))
        self._runs = runs
        return deepcopy(spec)

    request_continuation = stage_continuation

    def _unassign(self, entry: InboxEntry, reason: str) -> InboxEntry:
        retries = entry.no_progress_count + 1
        return replace(entry, assigned_run=None, no_progress_count=retries,
                       eligible=entry.eligible and retries <= self.limits.max_no_progress_retries,
                       deferred_reason=reason if retries > self.limits.max_no_progress_retries else entry.deferred_reason,
                       version=entry.version + 1)

    def commit_run(self, run_id: str, lease: str, result) -> RunRecord:
        run = self.check_lease(run_id, lease)
        state = self._validate_patch(run, result.patch)
        processed, deferred = tuple(result.processed_entry_ids), tuple(result.deferred_entries)
        if result.reason not in ("settled", "waiting", "budget_yield"):
            raise WorkspaceError("invalid_result")
        pset, dset = set(processed), {item[0] for item in deferred}
        if len(pset) != len(processed) or len(dset) != len(deferred) or pset & dset or (pset | dset) - set(run.assigned_entries):
            raise WorkspaceError("invalid_assignment", "only assigned entries can be handled once")
        proposed = tuple(self._validate_continuation(run, spec, state["affairs"]) for spec in result.continuations)
        if len({s.continuation_id for s in proposed}) != len(proposed) or {s.continuation_id: s for s in proposed} != {s.continuation_id: s for s in run.staged_continuations}:
            raise WorkspaceError("continuation_mismatch", "final set must exactly match staged requests")
        inbox, continuations, runs = dict(self._inbox), dict(self._continuations), dict(self._runs)
        for continuation_id in result.cancel_continuation_ids:
            current = continuations.get(continuation_id)
            if not current or current.status != "active":
                raise WorkspaceError("invalid_continuation", "only active continuations can be withdrawn")
            continuations[continuation_id] = replace(current, status="cancelled")
        for spec in proposed:
            if spec.continuation_id in continuations:
                raise WorkspaceError("identity_conflict")
            continuations[spec.continuation_id] = ContinuationRecord(spec, run_id)
        deferred_map = dict(deferred)
        for entry_id in run.assigned_entries:
            entry = inbox[entry_id]
            if entry.assigned_run != run_id:
                raise WorkspaceError("assignment_conflict")
            if entry_id in pset:
                inbox[entry_id] = replace(entry, processed=True, assigned_run=None, version=entry.version + 1)
            elif entry_id in dset:
                reason = deferred_map[entry_id]
                if type(reason) is not str or not reason.strip():
                    raise WorkspaceError("invalid_defer", "an explicit condition or pause reason is required")
                _metadata_text(reason, "defer reason", optional=False)
                inbox[entry_id] = replace(entry, assigned_run=None, eligible=False, deferred_reason=reason, version=entry.version + 1)
            else:
                inbox[entry_id] = self._unassign(entry, "no_progress_retry_exhausted")
        closed = replace(run, status="committed", staged_continuations=(), end_reason=result.reason)
        runs[run_id] = closed
        state.update(inbox=inbox, continuations=continuations, runs=runs)
        self._check_capacity(state)
        for name in ("affairs", "activities", "evidence_links", "inbox", "continuations", "runs"):
            setattr(self, "_" + name, state[name])
        self._expire_views(run_id)
        return deepcopy(closed)

    def revoke_run(self, run_id: str, reason: str = "interrupted") -> RunRecord:
        _metadata_text(reason, "run end reason", optional=False)
        run = self._runs.get(run_id)
        if not run:
            raise WorkspaceError("not_found")
        if run.status == "active":
            run = replace(run, status="revoked", end_reason=reason, staged_continuations=())
            runs = dict(self._runs)
            runs[run_id] = run
            self._check_capacity(self._prospective(runs=runs))
            self._runs = runs
            self._expire_views(run_id)
        return deepcopy(run)

    def release_run(self, run_id: str, reason: str = "failed") -> RunRecord:
        run = self.revoke_run(run_id, reason)
        if run.status != "committed":
            for entry_id in run.assigned_entries:
                entry = self._inbox[entry_id]
                if entry.assigned_run == run_id:
                    self._inbox[entry_id] = self._unassign(entry, reason)
            run = replace(run, status="released", staged_continuations=(), end_reason=reason)
            self._runs[run_id] = run
        return deepcopy(run)

    def finish_run(self, run_id: str, reason: str | None = None) -> RunRecord:
        """Called only by the scheduler after the old coroutine actually exited."""
        run = self._runs.get(run_id)
        if not run:
            raise WorkspaceError("not_found")
        if run.status in ("active", "revoked"):
            run = self.release_run(run_id, reason or run.end_reason or "no_result")
        run = replace(run, coroutine_exited=True)
        self._runs[run_id] = run
        if self._active_run == run_id:
            self._active_run = None
        self._expire_views(run_id)
        return deepcopy(run)

    def prepare_command(self, run_id: str, lease: str, command_id: str, kind: str,
                        arguments: object, reply_reserve_bytes: int = 4096) -> CommandRecord:
        self.check_lease(run_id, lease)
        _valid_id(command_id)
        old = self._commands.get(command_id)
        if old:
            if old.kind != kind or old.arguments != arguments:
                raise WorkspaceError("identity_conflict")
            return deepcopy(old)
        command = CommandRecord(command_id, kind, deepcopy(arguments), run_id)
        if type(reply_reserve_bytes) is not int or reply_reserve_bytes <= 0:
            raise WorkspaceError("invalid_reservation")
        commands = dict(self._commands)
        commands[command_id] = command
        state = self._prospective(commands=commands)
        self._check_capacity(state)
        _, size = self._usage(state)["intent"]
        if size + reply_reserve_bytes > self.limits.max_intent_bytes:
            raise WorkspaceError("capacity_exceeded", "command reply audit")
        self._commands = commands
        self._command_reply_reservations[command_id] = reply_reserve_bytes
        return deepcopy(command)

    def record_command_reply(self, command_id: str, reply: object, status: str = "applied") -> CommandRecord:
        _metadata_text(status, "command status", 64, optional=False)
        command = self._commands.get(command_id)
        if not command:
            raise WorkspaceError("not_prepared")
        if command.status == "applied":
            if command.reply != reply:
                raise WorkspaceError("identity_conflict")
            return deepcopy(command)
        updated = replace(command, reply=deepcopy(reply), status=status)
        if _size(updated) - _size(command) > self._command_reply_reservations.get(command_id, 0):
            raise WorkspaceError("reply_too_large", "command audit reply exceeds prepared capacity")
        command = updated
        self._commands[command_id] = command
        self._command_reply_reservations.pop(command_id, None)
        return deepcopy(command)

    def get_command(self, command_id: str) -> CommandRecord:
        if command_id not in self._commands:
            raise WorkspaceError("not_found")
        return deepcopy(self._commands[command_id])

    def _expire_views(self, run_id: str) -> None:
        for view_id in tuple(self._views):
            if self._views[view_id][0] == run_id:
                del self._views[view_id]

    def build_view(self, run_id: str, lease: str, query: WorkspaceQuery | None = None,
                   limits: ViewLimits | None = None) -> WorkspaceView:
        run = self.check_lease(run_id, lease)
        query, limits = query or WorkspaceQuery(), limits or ViewLimits(max_bytes=run.budget.max_context_bytes)
        allowed = set(self._names) - {"reservations", "runs"}
        if type(query) is not WorkspaceQuery or not query.kinds or set(query.kinds) - allowed:
            raise WorkspaceError("invalid_query")
        if len(query.ids) > self.limits.max_view_records:
            raise WorkspaceError("invalid_query")
        items, matched = [], set()
        # Assignment evidence and pending actions are placed before old history.
        for kind in query.kinds:
            for key, record in getattr(self, "_" + kind).items():
                record_id = key if isinstance(key, str) else stable_id(kind, key)
                if query.ids and record_id not in query.ids:
                    continue
                matched.add(record_id)
                items.append(ViewItem(kind, record_id, getattr(record, "version", 1), deepcopy(record)))
        if not query.ids:
            assigned = set(run.assigned_entries)
            def priority(item):
                if item.kind == "inbox" and item.record_id in assigned:
                    return 0
                if item.kind == "actions" and self._requests[item.value.request_ref].status not in ("terminal", "rejected", "abandoned"):
                    return 1
                return {"affairs": 2, "actions": 3, "activities": 4, "inbox": 5}.get(item.kind, 6)
            # Sort is stable within each source collection and then frozen.
            items.sort(key=priority)
        total_records = len(items)
        if len(items) > self.limits.max_view_records or _size(tuple(items)) > self.limits.max_view_bytes:
            # Views hold immutable references for omitted bodies instead of
            # silently deleting history. Explicit reference reads remain possible.
            running_bytes, bounded = 0, []
            for item in items:
                if len(bounded) >= self.limits.max_view_records:
                    break
                size = _size(item)
                if running_bytes + size > self.limits.max_view_bytes:
                    item = replace(item, value=None, omitted=True)
                    size = _size(item)
                if running_bytes + size > self.limits.max_view_bytes:
                    break
                bounded.append(item)
                running_bytes += size
            items = bounded
        self._view_sequence += 1
        view_id = f"view-{self._view_sequence}"
        if len(self._views) >= self.limits.max_views:
            del self._views[next(iter(self._views))]
        self._views[view_id] = (run_id, tuple(items), tuple(i for i in query.ids if i not in matched), total_records)
        versions = tuple((item.record_id, item.version) for item in items if item.kind == "affairs")
        runs = dict(self._runs)
        runs[run_id] = replace(run, read_versions=tuple(dict(run.read_versions + versions).items()))
        self._check_capacity(self._prospective(runs=runs))
        self._runs = runs
        return self._page(run_id, lease, view_id, 0, limits)

    def _page(self, run_id: str, lease: str, view_id: str, offset: int, limits: ViewLimits) -> WorkspaceView:
        try:
            self.check_lease(run_id, lease)
        except WorkspaceError as exc:
            raise WorkspaceError("view_expired") from exc
        view = self._views.get(view_id)
        if not view or view[0] != run_id:
            raise WorkspaceError("view_expired")
        if type(limits) is not ViewLimits or type(limits.max_records) is not int or type(limits.max_bytes) is not int or limits.max_records < 1 or limits.max_bytes < 256:
            raise WorkspaceError("invalid_limit")
        if limits.max_records > self.limits.max_view_records or limits.max_bytes > self.limits.max_view_bytes:
            raise WorkspaceError("invalid_limit")
        _, records, missing, total_records = view
        if offset < 0 or offset > len(records):
            raise WorkspaceError("invalid_cursor")
        selected, used = [], 192
        index = offset
        while index < len(records) and len(selected) < limits.max_records:
            item = records[index]
            size = _size(item)
            if used + size > limits.max_bytes:
                if selected:
                    break
                item = replace(item, value=None, omitted=True)
                size = _size(item)
                if used + size > limits.max_bytes:
                    raise WorkspaceError("context_too_small", "cannot retain identity metadata")
            selected.append(item)
            used += size
            index += 1
        cursor = f"{view_id}:{index}" if index < len(records) else None
        result = WorkspaceView(view_id, run_id, tuple(selected), cursor, total_records,
                               total_records - len(selected) + sum(i.omitted for i in selected), missing,
                               bool(cursor or total_records > len(records) or any(i.omitted for i in selected)), used)
        while _size(result) > limits.max_bytes and selected:
            if len(selected) == 1 and selected[0].value is not None:
                selected[0] = replace(selected[0], value=None, omitted=True)
            else:
                selected.pop()
                index -= 1
            result = replace(result, items=tuple(selected), cursor=f"{view_id}:{index}" if index < len(records) else None,
                             omitted_records=total_records - len(selected) + sum(i.omitted for i in selected), truncated=True)
        if not selected and offset < len(records):
            raise WorkspaceError("context_too_small", "cannot retain identity metadata")
        return replace(result, encoded_bytes=_size(result))

    def read_workspace(self, run_id: str, lease: str, query: WorkspaceQuery | None = None,
                       cursor: str | None = None, limits: ViewLimits | None = None) -> WorkspaceView:
        if cursor is None:
            self.consume_budget(run_id, lease, "reads")
            return self.build_view(run_id, lease, query, limits)
        try:
            view_id, offset = cursor.rsplit(":", 1)
            position = int(offset)
        except (ValueError, AttributeError) as exc:
            raise WorkspaceError("invalid_cursor") from exc
        result = self._page(run_id, lease, view_id, position, limits or ViewLimits())
        self.consume_budget(run_id, lease, "reads")
        return result
