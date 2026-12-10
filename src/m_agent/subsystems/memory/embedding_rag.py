"""Bounded semantic memory backed exclusively by an injected embedding provider.

The provider performs external inference. This subsystem owns request identity,
atomic index publication and fixed-version retrieval; a failed provider call never
falls back to lexical ranking or publishes a partial batch.
"""

from __future__ import annotations

import asyncio
import math
from dataclasses import replace
from typing import Protocol

from ...contracts.data import (Limits, MemoryWriteEffects, MemoryWriteValue,
    ProtocolError, ResultPayload, RetrievalItem, RetrievalValue)
from ...contracts.validation import encode
from ..base import RequestRecord
from .simple_rag import MemoryState, SimpleRagSubsystem


class EmbeddingClient(Protocol):
    async def embed(self, texts: list[str]) -> list[list[float]]: ...


class EmbeddingRagSubsystem(SimpleRagSubsystem):
    def __init__(self, client: EmbeddingClient, subsystem_id: str = "memory.rag",
                 limits: Limits | None = None, *, max_materials: int = 256,
                 max_chunks: int = 2048, max_vector_dimensions: int = 4096,
                 embedding_batch_size: int = 16) -> None:
        for name, value in (("max_materials", max_materials), ("max_chunks", max_chunks),
                            ("max_vector_dimensions", max_vector_dimensions),
                            ("embedding_batch_size", embedding_batch_size)):
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if not callable(getattr(client, "embed", None)):
            raise ValueError("An asynchronous embedding client is required")
        super().__init__(subsystem_id, limits)
        self._client = client
        self.max_materials = max_materials
        self.max_chunks = max_chunks
        self.max_vector_dimensions = max_vector_dimensions
        self.embedding_batch_size = embedding_batch_size
        self._vectors: tuple[tuple[float, ...], ...] = ()
        self._embedding_dimension: int | None = None

    def _normalize_vectors(self, values, count: int,
                           dimension: int | None) -> tuple[tuple[float, ...], ...]:
        if not isinstance(values, (list, tuple)) or len(values) != count:
            raise ValueError("Embedding provider returned an incorrect vector count")
        vectors = []
        for vector in values:
            if not isinstance(vector, (list, tuple)) or not 1 <= len(vector) <= self.max_vector_dimensions:
                raise ValueError("Embedding provider returned an invalid vector dimension")
            if dimension is None:
                dimension = len(vector)
            if len(vector) != dimension:
                raise ValueError("Embedding provider changed vector dimensions")
            if any(type(value) not in (int, float) or not math.isfinite(value) for value in vector):
                raise ValueError("Embedding provider returned a non-finite or non-numeric vector")
            # hypot avoids overflow when providers return large finite components.
            norm = math.hypot(*vector)
            if not math.isfinite(norm) or norm <= 0:
                raise ValueError("Embedding provider returned an invalid vector norm")
            vectors.append(tuple(float(value) / norm for value in vector))
        return tuple(vectors)

    async def _embed(self, texts: list[str], dimension: int | None):
        vectors: tuple[tuple[float, ...], ...] = ()
        for start in range(0, len(texts), self.embedding_batch_size):
            batch = texts[start:start + self.embedding_batch_size]
            received = await self._client.embed(batch)
            normalized = self._normalize_vectors(received, len(batch), dimension)
            if dimension is None:
                dimension = len(normalized[0])
            vectors += normalized
        return vectors

    def _check_write(self, materials) -> ProtocolError | None:
        for material in materials:
            previous = self._materials.get(material.material_id)
            if previous is not None and previous != material:
                return ProtocolError("material_conflict", material.material_id)
        added = tuple(item for item in materials if item.material_id not in self._materials)
        if len(self._materials) + len(added) > self.max_materials:
            return ProtocolError("memory_capacity_exceeded", "Material capacity exhausted")
        added_chunks = sum((len(item.text) + 255) // 256 for item in added)
        if len(self._chunks) + added_chunks > self.max_chunks:
            return ProtocolError("memory_capacity_exceeded", "Vector chunk capacity exhausted")
        return None

    async def _ingest(self, record: RequestRecord) -> None:
        materials = record.arguments.materials
        error = self._check_write(materials)
        if error is not None:
            self._finish(record, ResultPayload("failed", failure=error, effects=MemoryWriteEffects(False)))
            return
        absent = tuple(item for item in materials if item.material_id not in self._materials)
        prepared = await asyncio.to_thread(self._prepare, absent)
        prepared_chunks = tuple(chunk for item in absent for chunk in prepared[item.material_id])
        vectors = await self._embed([chunk.text for chunk in prepared_chunks], self._embedding_dimension)
        by_chunk = {chunk.chunk_id: vector for chunk, vector in zip(prepared_chunks, vectors)}

        # Recheck after every provider await. No await may separate this check,
        # index publication and the reliable completion report.
        error = self._check_write(materials)
        if error is None and vectors and self._embedding_dimension not in (None, len(vectors[0])):
            error = ProtocolError("provider_error", "Embedding provider changed vector dimensions")
        if error is not None:
            self._finish(record, ResultPayload("failed", failure=error, effects=MemoryWriteEffects(False)))
            return
        added = tuple(item.material_id for item in materials if item.material_id not in self._materials)
        existing = tuple(item.material_id for item in materials if item.material_id in self._materials)
        version = self._index_version + bool(added)
        new_materials = {**self._materials, **{item.material_id: item for item in materials}}
        additions = tuple(chunk for mid in added for chunk in prepared[mid])
        new_chunks = self._chunks + additions
        new_vectors = self._vectors + tuple(by_chunk[chunk.chunk_id] for chunk in additions)

        def publish() -> None:
            self._materials = new_materials
            self._chunks = new_chunks
            self._vectors = new_vectors
            self._index_version = version
            if new_vectors:
                self._embedding_dimension = len(new_vectors[0])

        value = MemoryWriteValue(tuple(item.material_id for item in materials), added, existing, version)
        self._finish(record, ResultPayload("succeeded", value,
                     effects=MemoryWriteEffects(bool(added), added, version)), commit=publish)

    @staticmethod
    def _rank_vectors(arguments, chunks, vectors, query) -> tuple[RetrievalItem, ...]:
        items = []
        for chunk, vector in zip(chunks, vectors):
            filters = arguments.filters
            if filters is not None:
                if filters.material_ids is not None and chunk.material_id not in filters.material_ids:
                    continue
                if filters.source_ids is not None and chunk.source.source_id not in filters.source_ids:
                    continue
            score = max(-1.0, min(1.0, math.fsum(a * b for a, b in zip(query, vector))))
            items.append(replace(chunk, score=score))
        items.sort(key=lambda item: (-item.score, item.material_id, item.locator.start))
        return tuple(items[:arguments.top_k])

    async def _retrieve(self, record: RequestRecord) -> None:
        version, chunks, vectors = self._index_version, self._chunks, self._vectors
        dimension = self._embedding_dimension
        if chunks:
            query, = await self._embed([record.arguments.query], dimension)
            items = await asyncio.to_thread(self._rank_vectors, record.arguments, chunks, vectors, query)
        else:
            items = ()
        value = RetrievalValue(record.arguments.query, version, items, "embedding_cosine; higher is more relevant")
        while value.items and len(encode(self._make_report(record, ResultPayload("succeeded", value)))) > self.limits.max_report_bytes:
            value = replace(value, items=value.items[:-1], truncated=True)
        if items and not value.items:
            self._finish(record, ResultPayload("failed", failure=ProtocolError("result_too_large", "No matching excerpt fits")))
        else:
            self._finish(record, ResultPayload("succeeded", value))

    def _domain_state(self):
        return MemoryState(self._index_version, len(self._materials), len(self._chunks), "embedding_cosine")
