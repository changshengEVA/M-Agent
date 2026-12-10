"""Small immutable index snapshots and local lexical retrieval, without an LLM."""

from __future__ import annotations

import asyncio
import math
import re
from collections import Counter
from dataclasses import dataclass, replace
from uuid import uuid4

from ...contracts.data import (CapabilityDescriptor, CapabilityRequest, ChunkLocation,
    Limits, MemoryWriteEffects, MemoryWriteValue, ProtocolError, ResultPayload,
    RetrievalItem, RetrievalValue, SchemaRef, SubsystemDescriptor, WaitOptions)
from ...contracts.validation import encode, identifier, nonblank
from ..base import BaseSubsystem, RequestRecord


def _terms(text: str) -> Counter:
    terms = re.findall(r"[a-z0-9_]+|[\u3400-\u9fff]", text.casefold())
    chinese_runs = re.findall(r"[\u3400-\u9fff]+", text)
    return Counter(terms + [run[i:i + 2] for run in chinese_runs for i in range(len(run) - 1)])


@dataclass(frozen=True)
class MemoryState:
    visible_index_version: int
    material_count: int
    chunk_count: int
    retrieval_backend: str = "local_lexical_cosine"


class SimpleRagSubsystem(BaseSubsystem):
    def __init__(self, subsystem_id: str = "memory.rag", limits: Limits | None = None) -> None:
        write = CapabilityDescriptor("rag.ingest", "Atomically publish a small batch of source materials",
                                     "ingest", "direct", SchemaRef("MemoryWriteArguments"), SchemaRef("MemoryWriteValue"),
                                     default_wait_ms=5000, max_wait_ms=30000)
        read = CapabilityDescriptor("rag.retrieve", "Return source excerpts from one complete index version",
                                    "retrieve", "direct", SchemaRef("RetrievalArguments"), SchemaRef("RetrievalValue"),
                                    default_wait_ms=5000, max_wait_ms=30000)
        super().__init__(SubsystemDescriptor(subsystem_id, uuid4().hex, "memory", (write, read)), limits)
        self._materials = {}
        self._chunks: tuple[RetrievalItem, ...] = ()
        self._index_version = 1

    def _normalize(self, capability, arguments):
        if capability == "rag.ingest":
            if not 1 <= len(arguments.materials) <= 16:
                raise ValueError("A write batch must contain 1..16 materials")
            seen = set()
            for material in arguments.materials:
                identifier(material.material_id, "material_id")
                identifier(material.source.source_id, "source_id")
                if material.material_id in seen:
                    raise ValueError("Duplicate material_id in one batch")
                seen.add(material.material_id)
                nonblank(material.text, 65536)
                for value in (material.source.title, material.source.uri, material.source.locator):
                    if value is not None and len(value.encode("utf-8")) > 512:
                        raise ValueError("Source metadata is too large")
        else:
            nonblank(arguments.query, 1024, "query")
            if not 1 <= arguments.top_k <= 20:
                raise ValueError("top_k must be in 1..20")
            if arguments.filters is not None:
                for values in (arguments.filters.material_ids, arguments.filters.source_ids):
                    if values is not None:
                        if not 1 <= len(values) <= 128:
                            raise ValueError("A filter must contain 1..128 IDs")
                        for value in values:
                            identifier(value)
        return arguments

    async def ingest(self, request: CapabilityRequest, wait: WaitOptions = WaitOptions()):
        return await self._direct(request, "rag.ingest", wait)

    async def retrieve(self, request: CapabilityRequest, wait: WaitOptions = WaitOptions()):
        return await self._direct(request, "rag.retrieve", wait)

    @staticmethod
    def _prepare(materials) -> dict[str, tuple[RetrievalItem, ...]]:
        return {material.material_id: tuple(
            RetrievalItem(uuid4().hex, material.material_id, material.text[start:start + 256],
                          material.source, ChunkLocation(start, min(start + 256, len(material.text))))
            for start in range(0, len(material.text), 256)) for material in materials}

    async def _execute(self, record: RequestRecord) -> None:
        if record.capability == "rag.ingest":
            await self._ingest(record)
        else:
            await self._retrieve(record)

    async def _ingest(self, record: RequestRecord) -> None:
        materials = record.arguments.materials
        prepared = await asyncio.to_thread(self._prepare, materials)
        # No await from conflict recheck through publication: another write cannot interleave.
        for material in materials:
            previous = self._materials.get(material.material_id)
            if previous is not None and previous != material:
                self._finish(record, ResultPayload("failed", failure=ProtocolError("material_conflict", material.material_id),
                                                   effects=MemoryWriteEffects(False)))
                return
        added = tuple(item.material_id for item in materials if item.material_id not in self._materials)
        existing = tuple(item.material_id for item in materials if item.material_id in self._materials)
        version = self._index_version + bool(added)
        new_materials = {**self._materials, **{item.material_id: item for item in materials}}
        new_chunks = self._chunks + tuple(chunk for mid in added for chunk in prepared[mid])

        def publish() -> None:
            self._materials = new_materials
            self._chunks = new_chunks
            self._index_version = version

        value = MemoryWriteValue(tuple(item.material_id for item in materials), added, existing, version)
        self._finish(record, ResultPayload("succeeded", value, effects=MemoryWriteEffects(bool(added), added, version)),
                     commit=publish)

    @staticmethod
    def _rank(arguments, chunks) -> tuple[RetrievalItem, ...]:
        query = _terms(arguments.query)
        query_norm = math.sqrt(sum(value * value for value in query.values()))
        if not query_norm:
            return ()
        items = []
        for chunk in chunks:
            filters = arguments.filters
            if filters is not None:
                if filters.material_ids is not None and chunk.material_id not in filters.material_ids:
                    continue
                if filters.source_ids is not None and chunk.source.source_id not in filters.source_ids:
                    continue
            terms = _terms(chunk.text)
            overlap = sum(value * terms.get(term, 0) for term, value in query.items())
            if overlap:
                score = overlap / (query_norm * math.sqrt(sum(value * value for value in terms.values())))
                items.append(replace(chunk, score=score))
        items.sort(key=lambda item: (-item.score, item.material_id, item.locator.start))
        return tuple(items[:arguments.top_k])

    async def _retrieve(self, record: RequestRecord) -> None:
        version, chunks = self._index_version, self._chunks
        items = await asyncio.to_thread(self._rank, record.arguments, chunks)
        value = RetrievalValue(record.arguments.query, version, items, "lexical_cosine; higher is more relevant")
        while value.items and len(encode(self._make_report(record, ResultPayload("succeeded", value)))) > self.limits.max_report_bytes:
            value = replace(value, items=value.items[:-1], truncated=True)
        if items and not value.items:
            self._finish(record, ResultPayload("failed", failure=ProtocolError("result_too_large", "No matching excerpt fits")))
        else:
            self._finish(record, ResultPayload("succeeded", value))

    def _failure_effects(self, record: RequestRecord):
        return MemoryWriteEffects(False) if record.capability == "rag.ingest" else None

    def _domain_state(self):
        return MemoryState(self._index_version, len(self._materials), len(self._chunks))
