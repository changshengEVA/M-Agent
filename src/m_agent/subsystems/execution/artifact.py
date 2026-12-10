"""Owned background publication of real UTF-8 Markdown files.

Content is staged on a worker thread.  The final name is created atomically with
a same-directory hard link; it and its report publish without an intervening await. A
cancel request cannot remove an artifact that has already been published.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from ...contracts.data import (Accepted, CancelReply, CapabilityDescriptor,
    CapabilityRequest, Found, Limits, OperationReceipt, OperationRef,
    OperationSnapshot, ProtocolError, Rejected, ResultPayload, SchemaRef,
    SubsystemDescriptor, WaitOptions)
from ...contracts.validation import SchemaCatalog, builtin_schemas, encode, nonblank
from ..base import BaseSubsystem, RequestRecord, rejected


@dataclass(frozen=True)
class ArtifactArguments:
    title: str
    content: str
    filename: str = "brief.md"


@dataclass(frozen=True)
class ArtifactValue:
    artifact_id: str
    title: str
    name: str
    path: str
    bytes_written: int
    sha256: str
    preview: str


@dataclass(frozen=True)
class ArtifactReadArguments:
    artifact_id: str
    offset: int = 0
    max_chars: int = 12000


@dataclass(frozen=True)
class ArtifactReadValue:
    file: ArtifactValue
    text: str
    offset: int
    next_offset: int
    total_chars: int
    truncated: bool


@dataclass(frozen=True)
class ArtifactEffects:
    published: bool
    output_stopped_confirmed: bool
    cancel_requested: bool
    artifact_id: str | None = None
    path: str | None = None
    bytes_written: int = 0


def register_artifact_schemas(catalog: SchemaCatalog | None = None) -> SchemaCatalog:
    """Extend the registry's catalog before registering this subsystem."""
    catalog = catalog if catalog is not None else builtin_schemas()
    for model in (ArtifactArguments, ArtifactValue, ArtifactReadArguments, ArtifactReadValue):
        ref = SchemaRef(model.__name__)
        try:
            existing = catalog.resolve(ref)
        except ValueError:
            catalog.register(ref, model)
        else:
            if existing is not model:
                raise ValueError(f"Conflicting artifact schema: {ref.name}")
    return catalog


class ArtifactSubsystem(BaseSubsystem):
    def __init__(self, output_dir: str | Path,
                 subsystem_id: str = "execution.artifact", limits: Limits | None = None,
                 schemas: SchemaCatalog | None = None, *, max_content_bytes: int = 65536) -> None:
        if type(max_content_bytes) is not int or not 1 <= max_content_bytes <= 131072:
            raise ValueError("max_content_bytes must be within 1..131072")
        cap = CapabilityDescriptor(
            "artifact.publish",
            "Publish an actual UTF-8 Markdown file. Supply title, content, and a simple .md filename. "
            "Success confirms a file exists; acceptance alone does not. Cancellation cannot undo publication.",
            "submit", "background", SchemaRef("ArtifactArguments"), SchemaRef("ArtifactValue"),
            supports_cancel=True)
        read_cap = CapabilityDescriptor("artifact.read",
            "Read a published Markdown artifact by its opaque artifact_id; reverify actual file bytes and hash. "
            "Character offset and max_chars bound the response. Continue at next_offset when truncated.",
            "call", "direct", SchemaRef("ArtifactReadArguments"), SchemaRef("ArtifactReadValue"),
            default_wait_ms=1000, max_wait_ms=30000)
        super().__init__(SubsystemDescriptor(subsystem_id, uuid4().hex, "execution", (cap, read_cap)),
                         limits, register_artifact_schemas(schemas))
        self.output_dir = Path(output_dir).resolve()
        if len(str(self.output_dir).encode("utf-8")) > 512:
            raise ValueError("Output directory path exceeds 512 UTF-8 bytes")
        self.max_content_bytes = max_content_bytes
        self._operations: dict[str, RequestRecord] = {}
        self._artifacts: dict[str, ArtifactValue] = {}

    @property
    def artifacts(self) -> tuple[ArtifactValue, ...]:
        return tuple(self._artifacts.values())

    async def _initialize(self) -> None:
        await asyncio.to_thread(self.output_dir.mkdir, parents=True, exist_ok=True)
        if not self.output_dir.is_dir() or self.output_dir.resolve() != self.output_dir:
            raise ValueError("Output directory must remain a resolved directory")

    def _normalize(self, capability: str, arguments: ArtifactArguments | ArtifactReadArguments):
        if capability == "artifact.read":
            if not re.fullmatch(r"[a-f0-9]{32}", arguments.artifact_id):
                raise ValueError("Use a published artifact_id, not a filesystem path")
            if arguments.artifact_id not in self._artifacts:
                raise ValueError("Unknown artifact_id")
            if not 0 <= arguments.offset <= self.max_content_bytes or not 1 <= arguments.max_chars <= 12000:
                raise ValueError("Invalid artifact character offset or page size")
            return arguments
        nonblank(arguments.title, 256, "title")
        nonblank(arguments.content, self.max_content_bytes, "content")
        name = arguments.filename
        if (len(name.encode("utf-8")) > 120 or name != name.strip()
                or not name.lower().endswith(".md")
                or not re.fullmatch(r"[\w][\w .-]*\.md", name, re.IGNORECASE)
                or ".." in name):
            raise ValueError("filename must be a simple .md name without directory components")
        stem = name.split(".", 1)[0].upper()
        if stem in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                    *(f"LPT{i}" for i in range(1, 10))}:
            raise ValueError("filename cannot use a reserved device name")
        return arguments

    async def call(self, request: CapabilityRequest, wait: WaitOptions = WaitOptions()):
        if not isinstance(request, CapabilityRequest) or request.capability != "artifact.read":
            return rejected("unsupported_capability", "Expected artifact.read")
        return await self._direct(request, "artifact.read", wait)

    def _read_verified(self, artifact: ArtifactValue) -> bytes:
        target = Path(artifact.path)
        if (self.output_dir.resolve() != self.output_dir or target.parent != self.output_dir
                or target.name != artifact.name or target.resolve() != target):
            raise ValueError("Artifact path changed")
        before = target.lstat()
        if (not stat.S_ISREG(before.st_mode) or target.is_symlink()
                or getattr(before, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
                or before.st_size != artifact.bytes_written or before.st_size > self.max_content_bytes):
            raise ValueError("Artifact file changed")
        with target.open("rb") as handle:
            opened = os.fstat(handle.fileno())
            if (opened.st_dev, opened.st_ino, opened.st_size) != (before.st_dev, before.st_ino, before.st_size):
                raise ValueError("Artifact changed during open")
            data = handle.read(self.max_content_bytes + 1)
        after = target.lstat()
        if ((after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) !=
                (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
                or target.resolve() != target or self.output_dir.resolve() != self.output_dir
                or len(data) != artifact.bytes_written or hashlib.sha256(data).hexdigest() != artifact.sha256):
            raise ValueError("Artifact content changed")
        return data

    async def _execute(self, record: RequestRecord) -> None:
        arguments = record.arguments
        artifact = self._artifacts[arguments.artifact_id]
        text = (await asyncio.to_thread(self._read_verified, artifact)).decode("utf-8")
        if arguments.offset > len(text):
            raise ValueError("Artifact offset exceeds actual character count")
        end = min(len(text), arguments.offset + arguments.max_chars)
        def value_at(position):
            return ArtifactReadValue(artifact, text[arguments.offset:position], arguments.offset,
                                     position, len(text), position < len(text))
        value = value_at(end)
        # JSON control characters can consume six bytes per character. Use the
        # actual report encoding rather than assuming max_chars fits 64 KiB.
        read_budget = self.limits.max_report_bytes - 64  # Space for final timestamp formatting.
        if len(encode(self._make_report(record, ResultPayload("succeeded", value)))) > read_budget:
            low, high = arguments.offset, end
            while low < high:
                middle = (low + high + 1) // 2
                candidate = value_at(middle)
                if len(encode(self._make_report(record, ResultPayload("succeeded", candidate)))) <= read_budget:
                    low = middle
                else:
                    high = middle - 1
            if low == arguments.offset and end > arguments.offset:
                raise ValueError("Artifact metadata leaves no report capacity for a page")
            value = value_at(low)
        self._finish(record, ResultPayload("succeeded", value))

    def submit(self, request: CapabilityRequest) -> Accepted[OperationReceipt] | Rejected:
        admission = self._admit(request, "artifact.publish", background=True)
        if isinstance(admission, Rejected):
            return admission
        record, created = admission
        if created:
            self._operations[record.operation_ref.operation_id] = record
            self._spawn(self._publish_job(record))
        return Accepted(OperationReceipt(record.ref, record.operation_ref, record.accepted_at))

    def _operation(self, ref: OperationRef) -> RequestRecord | Rejected:
        try:
            self._validate_ref(ref, OperationRef)
        except ValueError as exc:
            return rejected("invalid_argument", str(exc))
        if not self._belongs(ref):
            return rejected("instance_mismatch", "Operation belongs to another instance")
        return self._operations.get(ref.operation_id) or rejected("operation_not_found", "Unknown operation")

    def _operation_snapshot(self, record: RequestRecord) -> OperationSnapshot:
        return OperationSnapshot(self._request_snapshot(record), record.operation_ref,
                                 record.cancel_event.is_set(), record.cancel_requested_at, None)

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
                self._finish_cancelled(record)
        return CancelReply(status, operation_ref, self._operation_snapshot(record))

    def _cancel_outstanding(self) -> None:
        for record in tuple(self._operations.values()):
            if record.report is None:
                self.cancel(record.operation_ref)

    def _failure_effects(self, record: RequestRecord) -> ArtifactEffects:
        return ArtifactEffects(False, True, record.cancel_event.is_set())

    def _finish_cancelled(self, record: RequestRecord) -> None:
        self._finish(record, ResultPayload("cancelled", effects=self._failure_effects(record)))

    def _stage(self, data: bytes) -> Path:
        """The only potentially slow disk write; safe to run in a worker thread."""
        if self.output_dir.resolve() != self.output_dir:
            raise ValueError("Output directory changed since startup")
        descriptor, name = tempfile.mkstemp(prefix=".artifact-", suffix=".tmp", dir=self.output_dir)
        staged = Path(name)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
        except BaseException:
            staged.unlink(missing_ok=True)
            raise
        return staged

    async def _publish_job(self, record: RequestRecord) -> None:
        if record.report is not None:
            return
        self._running(record)
        staged: Path | None = None
        try:
            arguments = record.arguments
            data = arguments.content.encode("utf-8")
            artifact_id = uuid4().hex
            target = self.output_dir / f"{artifact_id}-{arguments.filename}"
            value = ArtifactValue(artifact_id, arguments.title, target.name, str(target), len(data),
                                  hashlib.sha256(data).hexdigest(), data[:512].decode("utf-8", errors="ignore"))
            staged = await asyncio.to_thread(self._stage, data)
            if record.cancel_event.is_set():
                staged.unlink(missing_ok=True)
                staged = None
                self._finish_cancelled(record)
                return

            def commit() -> None:
                if self.output_dir.resolve() != self.output_dir:
                    raise ValueError("Output directory changed before publication")
                # link() atomically creates the final name and refuses to replace
                # an existing file. Both names are on the same filesystem.
                os.link(staged, target)
                self._artifacts[artifact_id] = value

            effects = ArtifactEffects(True, True, record.cancel_event.is_set(),
                                      artifact_id, str(target), len(data))
            self._finish(record, ResultPayload("succeeded", value, effects=effects), commit=commit)
        except Exception as exc:
            if record.report is None:
                self._finish(record, ResultPayload("failed",
                    failure=ProtocolError("artifact_write_failed", str(exc)[:256]),
                    effects=self._failure_effects(record)))
        finally:
            if staged is not None:
                # The final file remains intact when its staging name is removed.
                try:
                    staged.unlink(missing_ok=True)
                except OSError:
                    self._context.logger.warning("Artifact staging cleanup could not remove a temporary file")

    def _domain_state(self):
        return {"backend": "local_utf8_markdown", "published_count": len(self._artifacts),
                "output_dir": str(self.output_dir), "max_content_bytes": self.max_content_bytes,
                "active_operations": tuple(self._operation_snapshot(record)
                    for record in self._operations.values() if record.report is None)}
