"""Serial background speech with explicit cancellation and uncertain-state handling."""

from __future__ import annotations

import asyncio
from collections import deque
from uuid import uuid4
from weakref import WeakValueDictionary

from ...adapters.speech import SpeechCompletion
from ...clock import sleep, wait_for
from ...contracts.data import (Accepted, CancelReply, CapabilityDescriptor,
    CapabilityRequest, Found, Limits, OperationReceipt, OperationRef, OperationSnapshot,
    ProtocolError, Rejected, ResultPayload, SchemaRef, SpeechEffects, SpeechProgress,
    SpeechValue, SubsystemDescriptor)
from ...contracts.validation import identifier, nonblank, validate
from ..base import BaseSubsystem, RequestRecord, rejected


class DeviceBusyError(ValueError):
    code = "device_busy"


class SpeechSubsystem(BaseSubsystem):
    _devices: WeakValueDictionary = WeakValueDictionary()

    def __init__(self, subsystem_id: str = "execution.speech", limits: Limits | None = None) -> None:
        cap = CapabilityDescriptor("speech.speak", "Synthesize and play speech; success requires confirmed completion",
                                   "submit", "background", SchemaRef("SpeechArguments"),
                                   SchemaRef("SpeechValue"), supports_cancel=True)
        super().__init__(SubsystemDescriptor(subsystem_id, uuid4().hex, "execution", (cap,)), limits)
        self._adapter = None
        self._device_id: str | None = None
        self._queue: deque[RequestRecord] = deque()
        self._operations: dict[str, RequestRecord] = {}
        self._worker: asyncio.Task | None = None

    async def _initialize(self) -> None:
        adapter = self._context.adapters.get("speech")
        if adapter is None or not all(callable(getattr(adapter, name, None)) for name in ("open", "close", "speak", "reconcile")):
            raise ValueError("A speech adapter with open/close/speak/reconcile is required")
        identifier(adapter.device_id, "device_id")
        owner = self._devices.get(adapter.device_id)
        if owner is not None and owner is not self:
            raise DeviceBusyError("This device is already owned by a speech instance")
        timeout = self._context.config.get("startup_timeout_ms", 5000)
        if type(timeout) is not int or timeout <= 0:
            raise ValueError("startup_timeout_ms must be positive")
        self._devices[adapter.device_id] = self
        self._device_id = adapter.device_id
        self._adapter = adapter
        await wait_for(self._clock, adapter.open(), timeout / 1000)

    async def _close(self) -> None:
        if self._adapter is not None:
            await self._adapter.close()
            self._adapter = None
        if self._device_id is not None and self._devices.get(self._device_id) is self:
            del self._devices[self._device_id]

    def _normalize(self, capability, arguments):
        nonblank(arguments.text, 16384)
        return arguments

    def submit(self, request: CapabilityRequest) -> Accepted[OperationReceipt] | Rejected:
        admission = self._admit(request, "speech.speak", background=True)
        if isinstance(admission, Rejected):
            return admission
        record, created = admission
        if created:
            record.progress = SpeechProgress("queued", record.accepted_at, 0)
            self._operations[record.operation_ref.operation_id] = record
            self._queue.append(record)
            if self._worker is None or self._worker.done():
                self._worker = self._spawn(self._run_queue())
        return Accepted(OperationReceipt(record.ref, record.operation_ref, record.accepted_at))

    def _operation_snapshot(self, record: RequestRecord) -> OperationSnapshot:
        return OperationSnapshot(self._request_snapshot(record), record.operation_ref,
                                 record.cancel_event.is_set(), record.cancel_requested_at, record.progress)

    def _operation(self, ref: OperationRef) -> RequestRecord | Rejected:
        try:
            self._validate_ref(ref, OperationRef)
        except ValueError as exc:
            return rejected("invalid_argument", str(exc))
        if not self._belongs(ref):
            return rejected("instance_mismatch", "Operation belongs to another instance")
        return self._operations.get(ref.operation_id) or rejected("operation_not_found", "Unknown operation")

    def get_operation(self, operation_ref: OperationRef) -> Found[OperationSnapshot] | Rejected:
        record = self._operation(operation_ref)
        return record if isinstance(record, Rejected) else Found(self._operation_snapshot(record))

    def cancel(self, operation_ref: OperationRef) -> CancelReply | Rejected:
        record = self._operation(operation_ref)
        if isinstance(record, Rejected):
            return record
        if record.report is not None:
            status = "already_finished"
        elif record.cancel_event.is_set():
            status = "already_requested"
        else:
            record.cancel_event.set()
            record.cancel_requested_at = self._clock.now()
            record.version += 1
            self._touch()
            status = "accepted"
            if record.state == "queued":
                self._complete_speech(record, SpeechCompletion("cancelled", False, False, True, 0))
        return CancelReply(status, operation_ref, self._operation_snapshot(record))

    def _cancel_outstanding(self) -> None:
        for record in tuple(self._operations.values()):
            if record.report is None:
                self.cancel(record.operation_ref)

    def _progress(self, record: RequestRecord, progress: SpeechProgress) -> None:
        validate(progress, SpeechProgress)
        for value in (progress.confirmed_played_ms, progress.total_audio_ms):
            if value is not None and value < 0:
                raise ValueError("Audio positions cannot be negative")
        record.progress = progress
        record.last_confirmed_at = progress.observed_at
        record.version += 1
        self._touch()

    def _unknown(self, record: RequestRecord, reason: str) -> None:
        reason = reason[:256]
        if record.knowledge != "unknown" or record.uncertainty_reason != reason:
            record.knowledge = "unknown"
            record.uncertainty_reason = reason
            record.version += 1
            self._touch()

    def _complete_speech(self, record: RequestRecord, result: SpeechCompletion) -> bool:
        validate(result, SpeechCompletion)
        for position in (result.confirmed_played_ms, result.total_audio_ms):
            if position is not None and position < 0:
                raise ValueError("Audio positions cannot be negative")
        if result.playback_completed is True and result.playback_started is not True:
            raise ValueError("Completed playback must have started")
        if (result.confirmed_played_ms is not None and result.total_audio_ms is not None
                and result.confirmed_played_ms > result.total_audio_ms):
            raise ValueError("Confirmed playback cannot exceed total duration")
        if not result.output_stopped_confirmed:
            self._unknown(record, "Output may still be active")
            return False
        effects = SpeechEffects(result.playback_started, result.playback_completed, True,
                                result.confirmed_played_ms, record.cancel_event.is_set(), record.cancel_requested_at)
        if result.playback_completed is True:
            self._finish(record, ResultPayload("succeeded", SpeechValue(result.total_audio_ms), effects=effects))
        elif result.outcome == "cancelled" and record.cancel_event.is_set():
            self._finish(record, ResultPayload("cancelled", effects=effects))
        else:
            error = result.failure or ProtocolError("playback_unverified", "Full playback was not confirmed")
            error = ProtocolError(error.code[:128], error.message[:256],
                                  tuple((key[:64], value[:128]) for key, value in error.details[:4]))
            self._finish(record, ResultPayload("failed", failure=error, effects=effects))
        return True

    async def _run_queue(self) -> None:
        while self._queue:
            record = self._queue.popleft()
            if record.report is not None:
                continue
            self._running(record)
            try:
                result = await self._adapter.speak(record.operation_ref, record.arguments.text,
                                                   record.cancel_event, lambda update: self._progress(record, update))
                self._complete_speech(record, result)
            except Exception as exc:
                self._unknown(record, str(exc))
            # This instance owns reconciliation; no subject or central scheduler is required.
            while record.report is None:
                await sleep(self._clock, 0.05)
                try:
                    result = await self._adapter.reconcile(record.operation_ref)
                    if result is not None:
                        self._complete_speech(record, result)
                except Exception as exc:
                    self._unknown(record, str(exc))

    def _domain_state(self):
        return tuple(self._operation_snapshot(record) for record in self._operations.values() if record.report is None)
