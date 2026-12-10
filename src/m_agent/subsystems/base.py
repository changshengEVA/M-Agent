"""Instance-local lifecycle, admission and report retention; no central loop."""

from __future__ import annotations

import asyncio
import copy
import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from types import MappingProxyType
from uuid import uuid4

from ..contracts.data import (AckItem, AckResult, CapabilityRequest, Completed,
    Failed, Found, Incomplete, Limits, OperationRef, Pending, ProtocolError,
    Ready, Rejected, ReportRef, RequestRef, RequestSnapshot, ResultPayload,
    SampleBatch, SpeechProgress, StopOptions, Stopped, SubsystemDescriptor,
    SubsystemReport, SubsystemSnapshot, WaitOptions)
from ..contracts.interfaces import HostContext, SystemClock
from ..clock import wait_for
from ..contracts.validation import SchemaCatalog, builtin_schemas, encode, identifier, validate


def rejected(code: str, message: str) -> Rejected:
    return Rejected(ProtocolError(code, message[:256]))


@dataclass
class RequestRecord:
    ref: RequestRef
    capability: str
    arguments: object
    fingerprint: bytes
    context_ref: str | None
    accepted_at: datetime
    last_confirmed_at: datetime
    state: str = "queued"
    knowledge: str = "known"
    version: int = 1
    finished_at: datetime | None = None
    operation_ref: OperationRef | None = None
    report: SubsystemReport | None = None
    uncertainty_reason: str | None = None
    progress: SpeechProgress | None = None
    cancel_requested_at: datetime | None = None
    done: asyncio.Event = field(default_factory=asyncio.Event)
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)


class BaseSubsystem:
    def __init__(self, descriptor: SubsystemDescriptor, limits: Limits | None = None,
                 schemas: SchemaCatalog | None = None) -> None:
        self._descriptor = descriptor
        self.limits = limits or Limits()
        self._schemas = schemas if schemas is not None else builtin_schemas()
        self._capabilities = {cap.name: cap for cap in descriptor.capabilities}
        self._lifecycle = "registered"
        self._version = 1
        self._sequence = 0
        self._requests: dict[str, RequestRecord] = {}
        self._pending: dict[str, SubsystemReport] = {}
        self._known_reports: set[str] = set()
        self._clock = SystemClock()
        self._context: HostContext | None = None
        self._context_key: object = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._start_task: asyncio.Task | None = None
        self._stop_task: asyncio.Task | None = None
        self._tasks: set[asyncio.Task] = set()
        self._stop_mode = "drain"

    @property
    def descriptor(self) -> SubsystemDescriptor:
        return self._descriptor

    def _touch(self) -> None:
        self._version += 1

    def _spawn(self, coroutine) -> asyncio.Task:
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _check_loop(self) -> None:
        if self._loop is not None:
            try:
                current = asyncio.get_running_loop()
            except RuntimeError:
                raise ValueError("Use the subsystem from its owning event loop") from None
            if current is not self._loop:
                raise ValueError("Use the subsystem from its owning event loop")

    async def start(self, context: HostContext) -> Ready | Failed:
        try:
            self._check_loop()
            if not isinstance(context, HostContext):
                raise ValueError("Expected HostContext")
            config = copy.deepcopy(dict(context.config))
            adapters = dict(context.adapters)
            key = (encode(config), id(context.clock), id(context.logger),
                   tuple(sorted((name, id(adapter)) for name, adapter in adapters.items())))
            if self._context_key is not None and key != self._context_key:
                return Failed(ProtocolError("lifecycle_conflict", "Startup dependencies cannot change"))
            if self._lifecycle in ("stopping", "stopped", "faulted"):
                return Failed(ProtocolError("lifecycle_conflict", self._lifecycle))
            if self._lifecycle == "ready":
                return Ready(self.descriptor.instance_id, self.limits)
            if self._start_task is None:
                self._loop = asyncio.get_running_loop()
                self._context_key = key
                self._context = HostContext(MappingProxyType(config), MappingProxyType(adapters),
                                            context.clock, context.logger)
                self._clock = context.clock
                validate(self._clock.now(), datetime)
                self._lifecycle = "starting"
                self._touch()
                self._start_task = asyncio.create_task(self._start())
            return await asyncio.shield(self._start_task)
        except (ValueError, TypeError, AttributeError) as exc:
            return Failed(ProtocolError("invalid_argument", str(exc)[:256]))

    async def _start(self) -> Ready | Failed:
        try:
            await self._initialize()
            if self._lifecycle == "stopping":
                return Failed(ProtocolError("lifecycle_conflict", "Stop requested during startup"))
            self._lifecycle = "ready"
            self._touch()
            return Ready(self.descriptor.instance_id, self.limits)
        except Exception as exc:
            if self._lifecycle != "stopping":
                self._lifecycle = "faulted"
            self._touch()
            try:
                await self._close()
            except Exception:
                pass  # stop() can retry cleanup; this instance cannot be restarted.
            code = getattr(exc, "code", "initialization_failed")
            return Failed(ProtocolError(code, str(exc)[:256]))

    async def _initialize(self) -> None:
        pass

    async def _close(self) -> None:
        pass

    def _cancel_outstanding(self) -> None:
        pass

    async def stop(self, options: StopOptions) -> Stopped | Incomplete | Rejected:
        try:
            self._check_loop()
            validate(options, StopOptions)
            if options.wait_timeout_ms <= 0:
                raise ValueError("Stop wait must be positive")
        except ValueError as exc:
            return rejected("invalid_argument", str(exc))
        if self._loop is None:
            self._loop = asyncio.get_running_loop()
        if self._lifecycle == "stopped":
            return Stopped(len(self._pending))
        self._lifecycle = "stopping"
        self._touch()
        if options.mode == "cancel":
            self._stop_mode = "cancel"
        if self._stop_mode == "cancel":
            self._cancel_outstanding()
        if self._stop_task is None or self._stop_task.done():
            self._stop_task = asyncio.create_task(self._stop())
        try:
            return await wait_for(self._clock, asyncio.shield(self._stop_task), options.wait_timeout_ms / 1000)
        except asyncio.TimeoutError:
            return self._incomplete(ProtocolError("stop_wait_timeout", "Work or cleanup remains"))

    async def _stop(self) -> Stopped | Incomplete:
        try:
            if self._start_task is not None:
                await asyncio.shield(self._start_task)
            if self._stop_mode == "cancel":
                self._cancel_outstanding()
            active = [record.done.wait() for record in self._requests.values() if record.report is None]
            if active:
                await asyncio.gather(*active)
            if self._tasks:
                await asyncio.gather(*tuple(self._tasks))
            await self._close()
            self._lifecycle = "stopped"
            self._touch()
            return Stopped(len(self._pending))
        except Exception as exc:
            return self._incomplete(ProtocolError("cleanup_failed", str(exc)[:256]))

    def _incomplete(self, error: ProtocolError) -> Incomplete:
        active = tuple(record for record in self._requests.values() if record.report is None)
        return Incomplete(tuple(record.ref for record in active),
                          tuple(record.ref for record in active if record.knowledge == "unknown"), error)

    def _capacity_reason(self) -> str | None:
        active = sum(record.report is None for record in self._requests.values())
        if len(self._requests) >= self.limits.max_retained_requests:
            return "Request retention capacity exhausted"
        if active >= self.limits.max_inflight_requests:
            return "Inflight capacity exhausted"
        if len(self._pending) + active >= self.limits.max_pending_reports:
            return "Result slots exhausted"
        return None

    def _admit(self, request: CapabilityRequest, capability: str, deadline: float | None = None,
               background: bool = False) -> tuple[RequestRecord, bool] | Rejected:
        try:
            self._check_loop()
            validate(request, CapabilityRequest)
            identifier(request.request_id, "request_id")
            if request.context_ref is not None:
                identifier(request.context_ref, "context_ref")
            if request.capability != capability:
                return rejected("unsupported_capability", "Request does not match this entrypoint")
            cap = self._capabilities[capability]
            self._schemas.validate(cap.input_schema, request.arguments)
            arguments = self._normalize(capability, request.arguments)
            fingerprint = hashlib.sha256(encode((capability, arguments))).digest()
        except (ValueError, TypeError, KeyError) as exc:
            return rejected("invalid_argument", str(exc))
        old = self._requests.get(request.request_id)
        if old is not None:
            if old.fingerprint != fingerprint:
                return rejected("id_conflict", "Request identifier already has different arguments")
            return old, False
        if self._lifecycle != "ready":
            return rejected("stopping" if self._lifecycle in ("stopping", "stopped") else "not_ready",
                            "Instance is not accepting new requests")
        if deadline is not None and self._clock.monotonic() >= deadline:
            return rejected("wait_expired_before_accept", "Wait expired before admission")
        reason = self._capacity_reason()
        if reason:
            return rejected("capacity_exceeded", reason)
        now = self._clock.now()
        ref = RequestRef(self.descriptor.subsystem_id, self.descriptor.instance_id, request.request_id)
        operation = OperationRef(ref.subsystem_id, ref.instance_id, uuid4().hex) if background else None
        record = RequestRecord(ref, capability, arguments, fingerprint, request.context_ref, now, now,
                               operation_ref=operation)
        self._requests[request.request_id] = record
        self._touch()
        return record, True

    def _normalize(self, capability: str, arguments: object) -> object:
        return arguments

    async def _direct(self, request: CapabilityRequest, capability: str, wait: WaitOptions):
        started = self._clock.monotonic()
        try:
            validate(wait, WaitOptions)
            cap = self._capabilities[capability]
            budget = cap.default_wait_ms if wait.wait_timeout_ms is None else wait.wait_timeout_ms
            if type(budget) is not int or not 0 < budget <= cap.max_wait_ms:
                raise ValueError("Waiting budget is outside the capability limits")
        except ValueError as exc:
            return rejected("invalid_argument", str(exc))
        deadline = started + budget / 1000
        admitted = self._admit(request, capability, deadline)
        if isinstance(admitted, Rejected):
            return admitted
        record, created = admitted
        if created:
            self._spawn(self._direct_job(record))
        if record.report is None:
            remaining = deadline - self._clock.monotonic()
            if remaining > 0:
                try:
                    await wait_for(self._clock, record.done.wait(), remaining)
                except asyncio.TimeoutError:
                    pass
        return Completed(record.report) if record.report is not None else Pending(record.ref)

    async def _direct_job(self, record: RequestRecord) -> None:
        self._running(record)
        try:
            await self._execute(record)
        except Exception as exc:
            if record.report is None:
                self._finish(record, ResultPayload("failed", failure=ProtocolError("provider_error", str(exc)[:256]),
                                                   effects=self._failure_effects(record)))

    async def _execute(self, record: RequestRecord) -> None:
        raise NotImplementedError

    def _failure_effects(self, record: RequestRecord) -> object | None:
        return None

    def _running(self, record: RequestRecord) -> None:
        record.state = "running"
        record.last_confirmed_at = self._clock.now()
        record.version += 1
        self._touch()

    def _make_report(self, record: RequestRecord, payload: object, kind: str | None = None) -> SubsystemReport:
        return SubsystemReport(uuid4().hex, self.descriptor.subsystem_id, self.descriptor.instance_id,
                               self._sequence + 1, kind or ("operation.finished" if record.operation_ref else "request.finished"),
                               self._clock.now(), record.ref.request_id, payload,
                               record.operation_ref.operation_id if record.operation_ref else None)

    def _finish(self, record: RequestRecord, payload: ResultPayload, commit=None) -> None:
        if record.report is not None:
            return
        if payload.outcome == "succeeded":
            self._schemas.validate(self._capabilities[record.capability].output_schema, payload.value)
        report = self._make_report(record, payload)
        if len(encode(report)) > self.limits.max_report_bytes:
            payload = ResultPayload("failed", failure=ProtocolError("result_too_large", "Result exceeds report budget"),
                                    effects=self._failure_effects(record) if commit is not None else payload.effects)
            report = self._make_report(record, payload)
            commit = None
        if commit is not None:
            commit()  # In-memory publication, with no await between commit and report.
        self._publish(record, report, payload.outcome)

    def _publish(self, record: RequestRecord, report: SubsystemReport, state: str) -> None:
        if record.report is not None:
            raise RuntimeError("Terminal results are immutable")
        if len(encode(report)) > self.limits.max_report_bytes:
            raise ValueError("Report exceeds its reserved size")
        self._sequence = report.sequence
        self._pending[report.report_id] = report
        self._known_reports.add(report.report_id)
        record.report = report
        record.state = state
        record.knowledge = "known"
        record.uncertainty_reason = None
        record.finished_at = report.occurred_at
        record.last_confirmed_at = report.occurred_at
        record.version += 1
        record.done.set()
        self._touch()

    def _request_snapshot(self, record: RequestRecord) -> RequestSnapshot:
        return RequestSnapshot(record.ref, record.capability, record.context_ref, record.state,
                               record.knowledge, record.version, self._clock.now(), record.last_confirmed_at,
                               record.accepted_at, record.finished_at, record.operation_ref, record.report,
                               record.uncertainty_reason)

    def _validate_ref(self, ref: object, model: type) -> None:
        self._check_loop()
        validate(ref, model)
        for value in vars(ref).values():
            identifier(value)

    def _belongs(self, ref) -> bool:
        return (ref.subsystem_id, ref.instance_id) == (self.descriptor.subsystem_id, self.descriptor.instance_id)

    def get_request(self, request_ref: RequestRef) -> Found[RequestSnapshot] | Rejected:
        try:
            self._validate_ref(request_ref, RequestRef)
        except ValueError as exc:
            return rejected("invalid_argument", str(exc))
        if not self._belongs(request_ref):
            return rejected("instance_mismatch", "Request belongs to another instance")
        record = self._requests.get(request_ref.request_id)
        return Found(self._request_snapshot(record)) if record else rejected("request_not_found", "Unknown request")

    def _domain_state(self) -> object:
        return ()

    def sample(self, max_reports: int) -> SampleBatch | Rejected:
        try:
            self._check_loop()
            if type(max_reports) is not int or not 1 <= max_reports <= self.limits.max_sample_reports:
                raise ValueError("Invalid sample size")
        except ValueError as exc:
            return rejected("invalid_argument", str(exc))
        active = tuple(self._request_snapshot(record) for record in self._requests.values() if record.report is None)
        reason = self._lifecycle if self._lifecycle != "ready" else self._capacity_reason()
        snapshot = SubsystemSnapshot(self._version, self._clock.now(), self._lifecycle, reason is None, reason,
                                     len(self._pending), len(active), active, self._domain_state())
        reports = tuple(self._pending.values())[:max_reports]
        return SampleBatch(self.descriptor.subsystem_id, self.descriptor.instance_id,
                           snapshot, reports, len(self._pending) > len(reports))

    def ack_reports(self, report_refs: tuple[ReportRef, ...]) -> AckResult | Rejected:
        try:
            self._check_loop()
            if not isinstance(report_refs, (tuple, list)) or len(report_refs) > self.limits.max_sample_reports:
                raise ValueError("Invalid acknowledgement batch")
            for ref in report_refs:
                self._validate_ref(ref, ReportRef)
            if any(not self._belongs(ref) for ref in report_refs):
                return rejected("instance_mismatch", "Acknowledgement batch contains another instance")
        except ValueError as exc:
            return rejected("invalid_argument", str(exc))
        items = []
        for ref in dict.fromkeys(report_refs):
            if ref.report_id in self._pending:
                del self._pending[ref.report_id]
                self._touch()
                status = "acked"
            else:
                status = "already_acked" if ref.report_id in self._known_reports else "not_found"
            items.append(AckItem(ref, status))
        return AckResult(tuple(items))
