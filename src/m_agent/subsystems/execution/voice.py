"""Real speech capability through the ordinary subsystem/gateway boundaries."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from uuid import uuid4

from ...contracts.data import (Accepted, CancelReply, CapabilityDescriptor, CapabilityRequest,
    Found, Limits, OperationReceipt, OperationRef, OperationSnapshot, ProtocolError,
    Rejected, ResultPayload, SchemaRef, SubsystemDescriptor)
from ...contracts.validation import SchemaCatalog, builtin_schemas, nonblank
from ...voice import VoiceService
from ..base import BaseSubsystem, RequestRecord, rejected


@dataclass(frozen=True)
class VoiceSynthesisArguments:
    text: str
    message_id: str | None = None


@dataclass(frozen=True)
class VoiceTranscriptionArguments:
    audio_id: str


@dataclass(frozen=True)
class VoiceValue:
    kind: str
    audio_id: str
    text: str
    media_type: str
    bytes_written: int
    sha256: str
    duration_seconds: float
    backend: str
    message_id: str | None = None


@dataclass(frozen=True)
class VoiceEffects:
    audio_produced: bool
    transcription_produced: bool
    local_stop_confirmed: bool
    remote_stop_confirmed: bool | None
    cancel_requested: bool
    audio_id: str | None = None
    bytes_written: int = 0


def register_voice_schemas(catalog: SchemaCatalog | None = None) -> SchemaCatalog:
    catalog = catalog if catalog is not None else builtin_schemas()
    for model in (VoiceSynthesisArguments, VoiceTranscriptionArguments, VoiceValue):
        reference = SchemaRef(model.__name__)
        try:
            known = catalog.resolve(reference)
        except ValueError:
            catalog.register(reference, model)
        else:
            if known is not model:
                raise ValueError("Conflicting voice schema")
    return catalog


class VoiceSubsystem(BaseSubsystem):
    def __init__(self, service: VoiceService, subsystem_id: str = "execution.voice",
                 limits: Limits | None = None, schemas: SchemaCatalog | None = None) -> None:
        capabilities = (
            CapabilityDescriptor("voice.synthesize", "Generate actual speech audio from text (max 2000 characters). "
                "A successful result confirms audio generation, not that a person heard playback.",
                "submit", "background", SchemaRef("VoiceSynthesisArguments"), SchemaRef("VoiceValue"), supports_cancel=True),
            CapabilityDescriptor("voice.transcribe", "Recognize a previously uploaded WAV audio_id with local SenseVoice. "
                "The result is a transcript for user confirmation; it does not automatically submit a chat message.",
                "submit", "background", SchemaRef("VoiceTranscriptionArguments"), SchemaRef("VoiceValue"), supports_cancel=True),
        )
        super().__init__(SubsystemDescriptor(subsystem_id, uuid4().hex, "execution", capabilities),
                         limits, register_voice_schemas(schemas))
        self.service = service
        self._operations: dict[str, RequestRecord] = {}
        self._jobs: dict[str, str] = {}

    def _normalize(self, capability, arguments):
        if capability == "voice.synthesize":
            nonblank(arguments.text, 8000, "text")
            if len(arguments.text) > 2000:
                raise ValueError("Speech is limited to 2000 characters")
            if arguments.message_id is not None:
                nonblank(arguments.message_id, 256, "message_id")
        elif capability == "voice.transcribe":
            nonblank(arguments.audio_id, 64, "audio_id")
            self.service.read_audio(arguments.audio_id)
        return arguments

    def submit(self, request: CapabilityRequest):
        if not isinstance(request, CapabilityRequest):
            return rejected("invalid_argument", "Expected CapabilityRequest")
        if request.capability not in {"voice.synthesize", "voice.transcribe"}:
            return rejected("unsupported_capability", "Unknown voice capability")
        admitted = self._admit(request, request.capability, background=True)
        if isinstance(admitted, Rejected):
            return admitted
        record, created = admitted
        if created:
            self._operations[record.operation_ref.operation_id] = record
            self._spawn(self._job(record))
        return Accepted(OperationReceipt(record.ref, record.operation_ref, record.accepted_at))

    def _operation(self, reference):
        try:
            self._validate_ref(reference, OperationRef)
        except ValueError as exc:
            return rejected("invalid_argument", str(exc))
        if not self._belongs(reference):
            return rejected("instance_mismatch", "Operation belongs to another voice instance")
        return self._operations.get(reference.operation_id) or rejected("operation_not_found", "Unknown voice operation")

    def _operation_snapshot(self, record):
        return OperationSnapshot(self._request_snapshot(record), record.operation_ref,
                                 record.cancel_event.is_set(), record.cancel_requested_at, None)

    def get_operation(self, reference):
        record = self._operation(reference)
        return record if isinstance(record, Rejected) else Found(self._operation_snapshot(record))

    def cancel(self, reference):
        record = self._operation(reference)
        if isinstance(record, Rejected):
            return record
        if record.report is not None:
            status = "already_finished"
        elif record.cancel_event.is_set():
            status = "already_requested"
        else:
            status = "accepted"
            record.cancel_event.set()
            record.cancel_requested_at = self._clock.now()
            record.version += 1
            self._touch()
            job_id = self._jobs.get(reference.operation_id)
            if job_id:
                self.service.cancel(job_id)
        return CancelReply(status, reference, self._operation_snapshot(record))

    def _cancel_outstanding(self):
        for record in self._operations.values():
            if record.report is None:
                self.cancel(record.operation_ref)

    async def _close(self):
        await self.service.close()

    def _failure_effects(self, record):
        return VoiceEffects(False, False, True, None if record.capability == "voice.synthesize" else True,
                            record.cancel_event.is_set())

    async def _job(self, record):
        self._running(record)
        try:
            if record.cancel_event.is_set():
                self._finish(record, ResultPayload("cancelled", effects=self._failure_effects(record)))
                return
            if record.capability == "voice.synthesize":
                operation = await self.service.submit_synthesis(record.ref.request_id,
                    record.arguments.text, record.arguments.message_id)
            else:
                operation = await self.service.submit_transcription(record.ref.request_id, record.arguments.audio_id)
            job_id = operation["operation_id"]
            self._jobs[record.operation_ref.operation_id] = job_id
            if record.cancel_event.is_set():
                self.service.cancel(job_id)
            result = await self.service.wait(job_id)
            data = result.get("value") or result.get("partial_effect") or {}
            produced_audio = record.capability == "voice.synthesize" and bool(data.get("audio_id"))
            effects = VoiceEffects(produced_audio, result["state"] == "succeeded" and not produced_audio,
                result["local_stop_confirmed"], result["remote_stop_confirmed"], record.cancel_event.is_set(),
                data.get("audio_id") if produced_audio else None, data.get("bytes", 0))
            if result["state"] == "succeeded":
                value = VoiceValue(result["kind"], data["audio_id"], data.get("text", ""),
                    data.get("media_type", ""), data.get("bytes", 0), data.get("sha256", ""),
                    float(data.get("duration_seconds", 0)), data["backend"], data.get("message_id"))
                payload = ResultPayload("succeeded", value, effects=effects)
            else:
                payload = ResultPayload(result["state"], failure=ProtocolError("voice_operation_failed",
                    result.get("error") or "Voice operation cancelled") if result["state"] == "failed" else None,
                    effects=effects)
            self._finish(record, payload)
        except Exception as exc:
            self._finish(record, ResultPayload("failed", failure=ProtocolError("voice_provider_error", str(exc)[:200]),
                                               effects=self._failure_effects(record)))

    def _domain_state(self):
        return self.service.snapshot(compact=True)
