"""Bounded, real file work behind the execution protocol.

Only opaque file identities cross the capability boundary. Every publication is
an immutable bundle (content plus metadata); edits publish another identity.
The repository survives a clean process restart, while request deduplication
retains the protocol's instance-local scope.
"""
from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import json
import os
import re
import shutil
import stat
import tempfile
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from ...contracts.data import (Accepted, CancelReply, CapabilityDescriptor,
    CapabilityRequest, Found, Limits, OperationReceipt, OperationRef,
    OperationSnapshot, ProtocolError, Rejected, ResultPayload, SchemaRef,
    SubsystemDescriptor, WaitOptions)
from ...contracts.validation import SchemaCatalog, builtin_schemas, identifier, validate
from ..base import BaseSubsystem, RequestRecord, rejected


@dataclass(frozen=True)
class FileInfo:
    file_id: str
    name: str
    media_type: str
    size_bytes: int
    sha256: str
    origin: str
    parent_file_id: str | None
    source_file_ids: tuple[str, ...]
    created_at: str


@dataclass(frozen=True)
class FileListArguments:
    limit: int = 32


@dataclass(frozen=True)
class FileReadArguments:
    file_id: str
    offset: int = 0
    max_chars: int = 12000


@dataclass(frozen=True)
class FileInspectCsvArguments:
    file_id: str
    sample_rows: int = 5


@dataclass(frozen=True)
class FileWriteArguments:
    filename: str
    content: str
    parent_file_id: str | None = None


@dataclass(frozen=True)
class FileMergeArguments:
    file_ids: tuple[str, ...]
    filename: str = "merged.md"
    separator: str = "\n\n"


@dataclass(frozen=True)
class FileTransformCsvArguments:
    file_id: str
    filename: str = "cleaned.csv"
    deduplicate_by: tuple[str, ...] = ()
    drop_empty_rows: bool = True


@dataclass(frozen=True)
class FileListValue:
    files: tuple[FileInfo, ...]
    total_count: int
    truncated: bool


@dataclass(frozen=True)
class FileReadValue:
    file: FileInfo
    text: str
    offset: int
    next_offset: int
    total_chars: int
    truncated: bool


@dataclass(frozen=True)
class FileCsvValue:
    file: FileInfo
    columns: tuple[str, ...]
    row_count: int
    empty_rows: int
    duplicate_rows: int
    missing_cells: int
    sample_rows: tuple[tuple[str, ...], ...]
    sample_truncated: bool


@dataclass(frozen=True)
class FileWriteValue:
    file: FileInfo
    input_rows: int | None = None
    output_rows: int | None = None
    removed_empty_rows: int = 0
    removed_duplicate_rows: int = 0


@dataclass(frozen=True)
class FileEffects:
    published: bool
    output_stopped_confirmed: bool
    cancel_requested: bool
    file_id: str | None = None
    bytes_written: int = 0
    sha256: str | None = None


FILE_ARGUMENT_TYPES = {
    "file.list": FileListArguments,
    "file.read": FileReadArguments,
    "file.inspect_csv": FileInspectCsvArguments,
    "file.write": FileWriteArguments,
    "file.merge": FileMergeArguments,
    "file.transform_csv": FileTransformCsvArguments,
}
_OUTPUT_TYPES = (FileListValue, FileReadValue, FileCsvValue, FileWriteValue)
_MEDIA = {".txt": "text/plain", ".md": "text/markdown", ".csv": "text/csv", ".json": "application/json"}
_ID = re.compile(r"[a-f0-9]{32}\Z")
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
             *(f"LPT{i}" for i in range(1, 10))}


def register_file_work_schemas(catalog: SchemaCatalog | None = None) -> SchemaCatalog:
    catalog = catalog if catalog is not None else builtin_schemas()
    for model in (*FILE_ARGUMENT_TYPES.values(), *_OUTPUT_TYPES, FileInfo):
        ref = SchemaRef(model.__name__)
        try:
            existing = catalog.resolve(ref)
        except ValueError:
            catalog.register(ref, model)
        else:
            if existing is not model:
                raise ValueError(f"Conflicting file schema: {ref.name}")
    return catalog


class FileWorkSubsystem(BaseSubsystem):
    def __init__(self, root_dir: str | Path, subsystem_id: str = "execution.files",
                 limits: Limits | None = None, schemas: SchemaCatalog | None = None, *,
                 max_files: int = 256, max_file_bytes: int = 524288,
                 max_total_bytes: int = 16777216) -> None:
        for key, value, maximum in (("max_files", max_files, 1024),
                ("max_file_bytes", max_file_bytes, 1048576),
                ("max_total_bytes", max_total_bytes, 67108864)):
            if type(value) is not int or not 1 <= value <= maximum:
                raise ValueError(f"{key} must be within 1..{maximum}")
        if max_file_bytes > max_total_bytes:
            raise ValueError("Single file limit exceeds repository limit")
        descriptions = (
            ("file.list", "List known real files, newest first; IDs are opaque. Partial list explicitly marks truncation.", FileListValue),
            ("file.read", "Read verified UTF-8 file content by file_id, with character offset and bounded max_chars. Continue at next_offset if truncated.", FileReadValue),
            ("file.inspect_csv", "Inspect a real CSV: columns, row/missing/duplicate counts, bounded sample. Never guesses absent values.", FileCsvValue),
            ("file.write", "Create a real UTF-8 txt/md/csv/json file. To revise a known file, supply parent_file_id; original is preserved. Success confirms publication, not user download.", FileWriteValue),
            ("file.merge", "Read actual source file_ids and concatenate their UTF-8 contents in supplied order using separator; publish a new file and preserve all originals.", FileWriteValue),
            ("file.transform_csv", "Clean a real CSV, optionally drop fully empty rows and keep the first row per deduplicate_by key. Empty key list compares all columns. Publish new CSV with exact input/output/removal counts; original is preserved.", FileWriteValue),
        )
        caps = []
        for index, (name, description, output) in enumerate(descriptions):
            background = index >= 3
            caps.append(CapabilityDescriptor(name, description, "submit" if background else "call",
                "background" if background else "direct", SchemaRef(FILE_ARGUMENT_TYPES[name].__name__),
                SchemaRef(output.__name__), supports_cancel=background,
                default_wait_ms=None if background else 1000, max_wait_ms=None if background else 30000))
        super().__init__(SubsystemDescriptor(subsystem_id, uuid4().hex, "execution", tuple(caps)),
                         limits, register_file_work_schemas(schemas))
        self.root_dir = Path(root_dir).absolute()
        if self.root_dir.resolve() != self.root_dir:
            raise ValueError("Repository path cannot traverse symbolic links or junctions")
        self.max_files, self.max_file_bytes, self.max_total_bytes = max_files, max_file_bytes, max_total_bytes
        self._files: dict[str, FileInfo] = {}
        self._operations: dict[str, RequestRecord] = {}
        self._uploads: dict[str, tuple[bytes, FileInfo | asyncio.Task]] = {}
        self._reserved_count = self._reserved_bytes = 0

    @property
    def files(self) -> tuple[FileInfo, ...]:
        return tuple(self._files.values())

    def get_file(self, file_id: str) -> FileInfo:
        self._file_id(file_id)
        try:
            return self._files[file_id]
        except KeyError:
            raise ValueError("Unknown file_id") from None

    @staticmethod
    def _file_id(value: str) -> None:
        if type(value) is not str or not _ID.fullmatch(value):
            raise ValueError("file_id must be a repository-issued opaque identity")

    @staticmethod
    def _filename(value: str) -> str:
        if (type(value) is not str or len(value.encode("utf-8")) > 120
                or value != value.strip() or not re.fullmatch(r"[\w][\w .-]*", value)
                or ".." in value or value.split(".", 1)[0].upper() in _RESERVED):
            raise ValueError("Filename must be a simple name without path or reserved device components")
        suffix = Path(value).suffix.lower()
        if suffix not in _MEDIA:
            raise ValueError("Supported files: UTF-8 .txt, .md, .csv, .json")
        return suffix

    @staticmethod
    def _not_link(path: Path, *, directory: bool) -> None:
        info = path.lstat()
        expected = stat.S_ISDIR if directory else stat.S_ISREG
        if (not expected(info.st_mode) or stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & 0x400
                or path.resolve() != path or (not directory and info.st_nlink != 1)):
            raise ValueError("Repository entries must be ordinary files/directories, without links or reparse points")

    def _check_root(self) -> None:
        self._not_link(self.root_dir, directory=True)

    async def _initialize(self) -> None:
        await asyncio.to_thread(self._load_repository)

    def _load_repository(self) -> None:
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self._check_root()
        loaded: dict[str, FileInfo] = {}
        total = 0
        # A dedicated repository rejects unexpected entries instead of silently
        # ignoring unaccounted bytes or following an attacker-provided path.
        for directory in self.root_dir.iterdir():
            self._file_id(directory.name)
            self._not_link(directory, directory=True)
            if {entry.name for entry in directory.iterdir()} != {"content", "metadata.json"}:
                raise ValueError("Incomplete or unexpected file bundle; inspect repository before restart")
            manifest = directory / "metadata.json"
            self._not_link(manifest, directory=False)
            if manifest.stat().st_size > 8192:
                raise ValueError("File metadata exceeds limit")
            metadata = json.loads(manifest.read_text(encoding="utf-8"))
            metadata["source_file_ids"] = tuple(metadata["source_file_ids"])
            file = FileInfo(**metadata)
            validate(file, FileInfo)
            suffix = self._filename(file.name)
            if (file.file_id != directory.name or file.media_type != _MEDIA[suffix]
                    or file.origin not in ("upload", "generated") or not 0 <= file.size_bytes <= self.max_file_bytes
                    or not re.fullmatch(r"[a-f0-9]{64}", file.sha256)
                    or len(file.source_file_ids) > 16):
                raise ValueError("Invalid file metadata")
            datetime.fromisoformat(file.created_at)
            for source in (*file.source_file_ids, *((file.parent_file_id,) if file.parent_file_id else ())):
                self._file_id(source)
            self._read_verified(file)
            loaded[file.file_id] = file
            total += file.size_bytes
            if len(loaded) > self.max_files or total > self.max_total_bytes:
                raise ValueError("Existing repository exceeds configured capacity")
        if any(source not in loaded for file in loaded.values()
               for source in (*file.source_file_ids, *((file.parent_file_id,) if file.parent_file_id else ()))):
            raise ValueError("File provenance references a missing source bundle")
        self._files = dict(sorted(loaded.items(), key=lambda item: (item[1].created_at, item[0])))

    def _read_verified(self, file: FileInfo) -> bytes:
        self._check_root()
        directory = self.root_dir / file.file_id
        self._not_link(directory, directory=True)
        path = directory / "content"
        self._not_link(path, directory=False)
        with path.open("rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != file.size_bytes:
                raise ValueError("File integrity check failed")
            data = handle.read(self.max_file_bytes + 1)
        if len(data) != file.size_bytes or hashlib.sha256(data).hexdigest() != file.sha256:
            raise ValueError("File integrity check failed")
        return data

    def read_bytes(self, file_id: str) -> bytes:
        """Host download boundary: verifies identity, containment, size and hash."""
        return self._read_verified(self.get_file(file_id))

    def _validate_content(self, name: str, data: bytes) -> str:
        suffix = self._filename(name)
        if type(data) is not bytes or len(data) > self.max_file_bytes:
            raise ValueError("File byte limit exceeded")
        text = data.decode("utf-8-sig")
        if "\x00" in text:
            raise ValueError("Binary NUL is not supported in text files")
        if suffix == ".json":
            def invalid_constant(value):
                raise ValueError(f"Non-standard JSON constant: {value}")
            json.loads(text, parse_constant=invalid_constant)
        if suffix == ".csv":
            self._csv(text)
        return text

    @staticmethod
    def _csv(text: str) -> tuple[tuple[str, ...], list[tuple[str, ...]]]:
        rows = csv.reader(io.StringIO(text, newline=""), strict=True)
        try:
            columns = tuple(next(rows))
        except StopIteration:
            raise ValueError("CSV requires a header row") from None
        if (not 1 <= len(columns) <= 128 or any(not item.strip() or len(item.encode("utf-8")) > 256 for item in columns)
                or len(set(columns)) != len(columns)):
            raise ValueError("CSV needs 1..128 unique, nonblank column names of at most 256 bytes")
        values = []
        for row in rows:
            if not row:
                row = [""] * len(columns)
            if len(row) != len(columns) or any(len(value.encode("utf-8")) > 32768 for value in row):
                raise ValueError("CSV row width differs from header or field exceeds 32768 bytes")
            values.append(tuple(row))
            if len(values) > 10000:
                raise ValueError("CSV exceeds 10000 data rows")
        return columns, values

    def _reserve(self, size: int) -> None:
        if (len(self._files) + self._reserved_count >= self.max_files
                or sum(file.size_bytes for file in self._files.values()) + self._reserved_bytes + size > self.max_total_bytes):
            raise ValueError("File repository capacity exhausted")
        self._reserved_count += 1
        self._reserved_bytes += size

    def _release(self, size: int) -> None:
        self._reserved_count -= 1
        self._reserved_bytes -= size

    def _stage(self, file: FileInfo, data: bytes) -> Path:
        self._check_root()
        directory = Path(tempfile.mkdtemp(prefix=".stage-", dir=self.root_dir))
        try:
            for name, body in (("content", data), ("metadata.json", json.dumps(asdict(file), ensure_ascii=False).encode("utf-8"))):
                with (directory / name).open("xb") as handle:
                    handle.write(body)
                    handle.flush()
                    os.fsync(handle.fileno())
        except BaseException:
            self._remove_stage(directory)
            raise
        return directory

    def _remove_stage(self, directory: Path) -> None:
        # Only this owned staging directory is removable. Never remove a final
        # identity, nor traverse a replaced directory/symlink while cleaning up.
        self._check_root()
        if directory.parent != self.root_dir or not directory.name.startswith(".stage-"):
            raise ValueError("Invalid staging cleanup target")
        if directory.exists():
            self._not_link(directory, directory=True)
            for entry in directory.iterdir():
                self._not_link(entry, directory=False)
                if entry.name not in ("content", "metadata.json"):
                    raise ValueError("Unexpected staging entry")
            shutil.rmtree(directory)

    def _metadata(self, filename: str, data: bytes, origin: str, parent: str | None,
                  sources: tuple[str, ...]) -> FileInfo:
        return FileInfo(uuid4().hex, filename, _MEDIA[self._filename(filename)], len(data),
            hashlib.sha256(data).hexdigest(), origin, parent, sources,
            self._clock.now().astimezone(timezone.utc).isoformat())

    def _publish_bundle(self, staged: Path, file: FileInfo) -> None:
        self._check_root()
        self._not_link(staged, directory=True)
        target = self.root_dir / file.file_id
        if target.exists():
            raise ValueError("File identity conflict")
        os.rename(staged, target)
        self._files[file.file_id] = file
        self._touch()

    async def store_upload(self, filename: str, data: bytes, upload_id: str | None = None) -> FileInfo:
        """Host ingress. Caller cancellation does not cancel an owned disk write.

        The caller subsequently sends a real user-text input containing returned
        metadata. This method does not invent a subject activity or completion.
        """
        self._check_loop()
        if self._lifecycle != "ready":
            raise ValueError("File repository is not accepting uploads")
        self._filename(filename)
        if type(data) is not bytes or len(data) > self.max_file_bytes:
            raise ValueError("File byte limit exceeded")
        if upload_id is not None:
            identifier(upload_id, "upload_id")
        fingerprint = hashlib.sha256(filename.encode("utf-8") + b"\x00" + data).digest()
        if upload_id in self._uploads:
            old_fingerprint, result = self._uploads[upload_id]
            if fingerprint != old_fingerprint:
                raise ValueError("upload_id already has different content")
            return await asyncio.shield(result) if isinstance(result, asyncio.Task) else result
        if sum(not task.done() for task in self._tasks) >= self.limits.max_inflight_requests:
            raise ValueError("File upload inflight capacity exhausted")
        self._reserve(len(data))
        task = self._spawn(self._upload_job(filename, data))
        # Retrieve errors even if the HTTP caller was disconnected. The caller's
        # awaited task still raises; this only avoids an unobserved owned-task
        # exception when that caller no longer exists.
        task.add_done_callback(lambda completed: None if completed.cancelled() else completed.exception())
        if upload_id is not None:
            self._uploads[upload_id] = (fingerprint, task)
            def done(completed):
                if completed.cancelled() or completed.exception() is not None:
                    self._uploads.pop(upload_id, None)
                else:
                    self._uploads[upload_id] = (fingerprint, completed.result())
            task.add_done_callback(done)
        return await asyncio.shield(task)

    async def _upload_job(self, filename: str, data: bytes) -> FileInfo:
        staged = None
        try:
            await asyncio.to_thread(self._validate_content, filename, data)
            file = self._metadata(filename, data, "upload", None, ())
            staged = await asyncio.to_thread(self._stage, file, data)
            self._publish_bundle(staged, file)
            staged = None
            return file
        finally:
            self._release(len(data))
            if staged is not None:
                self._remove_stage(staged)

    def _normalize(self, capability: str, arguments: object) -> object:
        if isinstance(arguments, FileListArguments):
            if not 1 <= arguments.limit <= 32:
                raise ValueError("limit must be within 1..32")
        elif isinstance(arguments, FileReadArguments):
            self.get_file(arguments.file_id)
            if arguments.offset < 0 or not 1 <= arguments.max_chars <= 12000:
                raise ValueError("offset must be nonnegative; max_chars must be within 1..12000")
        elif isinstance(arguments, FileInspectCsvArguments):
            if self.get_file(arguments.file_id).media_type != "text/csv" or not 0 <= arguments.sample_rows <= 10:
                raise ValueError("Expected a CSV file and sample_rows within 0..10")
        elif isinstance(arguments, FileWriteArguments):
            self._filename(arguments.filename)
            if len(arguments.content.encode("utf-8")) > self.max_file_bytes:
                raise ValueError("File byte limit exceeded")
            if arguments.parent_file_id is not None:
                self.get_file(arguments.parent_file_id)
        elif isinstance(arguments, FileMergeArguments):
            self._filename(arguments.filename)
            if not 1 <= len(arguments.file_ids) <= 16 or len(arguments.separator.encode("utf-8")) > 1024:
                raise ValueError("Merge needs 1..16 file IDs and at most 1024 separator bytes")
            for file_id in arguments.file_ids:
                self.get_file(file_id)
        elif isinstance(arguments, FileTransformCsvArguments):
            if self.get_file(arguments.file_id).media_type != "text/csv" or self._filename(arguments.filename) != ".csv":
                raise ValueError("CSV transformation needs a CSV source and .csv output")
            if len(arguments.deduplicate_by) > 128 or len(set(arguments.deduplicate_by)) != len(arguments.deduplicate_by):
                raise ValueError("Deduplication columns must be unique and bounded")
            if any(not key or len(key.encode("utf-8")) > 256 for key in arguments.deduplicate_by):
                raise ValueError("Invalid CSV column name")
        return arguments

    async def call(self, request: CapabilityRequest, wait: WaitOptions = WaitOptions()):
        if not isinstance(request, CapabilityRequest) or request.capability not in ("file.list", "file.read", "file.inspect_csv"):
            return rejected("unsupported_capability", "Expected a direct file capability")
        return await self._direct(request, request.capability, wait)

    async def _execute(self, record: RequestRecord) -> None:
        args = record.arguments
        if isinstance(args, FileListArguments):
            files = tuple(reversed(self.files))
            value = FileListValue(files[:args.limit], len(files), len(files) > args.limit)
        else:
            file = self.get_file(args.file_id)
            text = (await asyncio.to_thread(self._read_verified, file)).decode("utf-8-sig")
            if isinstance(args, FileReadArguments):
                if args.offset > len(text):
                    raise ValueError("Read offset exceeds character count")
                end = min(len(text), args.offset + args.max_chars)
                value = FileReadValue(file, text[args.offset:end], args.offset, end, len(text), end < len(text))
            else:
                columns, rows = await asyncio.to_thread(self._csv, text)
                sample, used, truncated = [], 0, False
                for row in rows[:args.sample_rows]:
                    clipped = tuple(cell[:128] for cell in row)
                    size = len(json.dumps(clipped, ensure_ascii=False).encode("utf-8"))
                    if used + size > 12000:
                        truncated = True
                        break
                    sample.append(clipped)
                    used += size
                    truncated |= clipped != row
                value = FileCsvValue(file, columns, len(rows), sum(not any(cell.strip() for cell in row) for row in rows),
                    len(rows) - len(set(rows)), sum(not cell.strip() for row in rows for cell in row), tuple(sample), truncated)
        self._finish(record, ResultPayload("succeeded", value))

    def submit(self, request: CapabilityRequest):
        if not isinstance(request, CapabilityRequest) or request.capability not in ("file.write", "file.merge", "file.transform_csv"):
            return rejected("unsupported_capability", "Expected a background file capability")
        admission = self._admit(request, request.capability, background=True)
        if isinstance(admission, Rejected):
            return admission
        record, created = admission
        if created:
            self._operations[record.operation_ref.operation_id] = record
            self._spawn(self._write_job(record))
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

    def get_operation(self, operation_ref: OperationRef):
        record = self._operation(operation_ref)
        return record if isinstance(record, Rejected) else Found(self._operation_snapshot(record))

    def cancel(self, operation_ref: OperationRef):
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
                self._finish(record, ResultPayload("cancelled", effects=self._failure_effects(record)))
        return CancelReply(status, operation_ref, self._operation_snapshot(record))

    def _cancel_outstanding(self) -> None:
        for record in tuple(self._operations.values()):
            if record.report is None:
                self.cancel(record.operation_ref)

    def _failure_effects(self, record: RequestRecord) -> FileEffects:
        return FileEffects(False, True, record.cancel_event.is_set())

    def _render(self, args) -> tuple[bytes, str | None, tuple[str, ...], tuple[int | None, int | None, int, int]]:
        if isinstance(args, FileWriteArguments):
            return args.content.encode("utf-8"), args.parent_file_id, ((args.parent_file_id,) if args.parent_file_id else ()), (None, None, 0, 0)
        if isinstance(args, FileMergeArguments):
            parts = [self.read_bytes(file_id).decode("utf-8-sig") for file_id in args.file_ids]
            return args.separator.join(parts).encode("utf-8"), None, args.file_ids, (None, None, 0, 0)
        columns, rows = self._csv(self.read_bytes(args.file_id).decode("utf-8-sig"))
        if any(key not in columns for key in args.deduplicate_by):
            raise ValueError("Unknown deduplication column")
        indices = tuple(columns.index(key) for key in args.deduplicate_by) or tuple(range(len(columns)))
        output, seen, empty, duplicate = [], set(), 0, 0
        for row in rows:
            if args.drop_empty_rows and not any(cell.strip() for cell in row):
                empty += 1
                continue
            key = tuple(row[index] for index in indices)
            if key in seen:
                duplicate += 1
                continue
            seen.add(key)
            output.append(row)
        target = io.StringIO(newline="")
        writer = csv.writer(target, lineterminator="\n")
        writer.writerow(columns)
        writer.writerows(output)
        return target.getvalue().encode("utf-8"), args.file_id, (args.file_id,), (len(rows), len(output), empty, duplicate)

    async def _write_job(self, record: RequestRecord) -> None:
        if record.report is not None:
            return
        self._running(record)
        staged, reserved = None, None
        try:
            data, parent, sources, counts = await asyncio.to_thread(self._render, record.arguments)
            await asyncio.to_thread(self._validate_content, record.arguments.filename, data)
            if record.cancel_event.is_set():
                self._finish(record, ResultPayload("cancelled", effects=self._failure_effects(record)))
                return
            self._reserve(len(data))
            reserved = len(data)
            file = self._metadata(record.arguments.filename, data, "generated", parent, sources)
            staged = await asyncio.to_thread(self._stage, file, data)
            if record.cancel_event.is_set():
                self._remove_stage(staged)
                staged = None
                self._finish(record, ResultPayload("cancelled", effects=self._failure_effects(record)))
                return
            effects = FileEffects(True, True, False, file.file_id, len(data), file.sha256)
            self._finish(record, ResultPayload("succeeded", FileWriteValue(file, *counts), effects=effects),
                         commit=lambda: self._publish_bundle(staged, file))
            if file.file_id in self._files:
                staged = None
        except Exception as exc:
            if record.report is None:
                self._finish(record, ResultPayload("failed", failure=ProtocolError("file_work_failed", str(exc)[:256]),
                                                   effects=self._failure_effects(record)))
        finally:
            if reserved is not None:
                self._release(reserved)
            if staged is not None:
                self._remove_stage(staged)

    def _domain_state(self):
        return {"backend": "real_local_files", "file_count": len(self._files),
            "total_bytes": sum(file.size_bytes for file in self._files.values()),
            "reserved_files": self._reserved_count, "reserved_bytes": self._reserved_bytes,
            "max_files": self.max_files, "max_file_bytes": self.max_file_bytes,
            "max_total_bytes": self.max_total_bytes, "supported_suffixes": tuple(_MEDIA),
            "active_operations": tuple(self._operation_snapshot(record) for record in self._operations.values()
                                       if record.report is None)}
