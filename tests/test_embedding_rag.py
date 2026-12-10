"""Semantic memory tests replace only the external embedding API boundary."""

import asyncio
import unittest

from m_agent.contracts.data import (CapabilityRequest, Completed, Limits, MemoryMaterial,
    MemoryWriteArguments, Ready, RetrievalArguments, RetrievalFilters, SourceRef,
    StopOptions, Stopped)
from m_agent.contracts.interfaces import HostContext
from m_agent.contracts.validation import encode
from m_agent.subsystems.memory.embedding_rag import EmbeddingRagSubsystem


def material(mid, text, source="handbook"):
    return MemoryMaterial(mid, text, SourceRef(source, "Working notes"))


def write(rid, *materials):
    return CapabilityRequest(rid, "rag.ingest", MemoryWriteArguments(tuple(materials)))


def query(rid, text="venue", **kwargs):
    return CapabilityRequest(rid, "rag.retrieve", RetrievalArguments(text, **kwargs))


class Embeddings:
    def __init__(self, values=None):
        self.values = values or {}
        self.calls = []
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.gated_text = None
        self.error = None
        self.raw = None

    async def embed(self, texts):
        self.calls.append(tuple(texts))
        if self.gated_text in texts:
            self.entered.set()
            await self.release.wait()
        if self.error is not None:
            raise self.error
        if self.raw is not None:
            return self.raw
        return [self.values.get(text, [1.0, 0.0]) for text in texts]


class EmbeddingRagTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.instances = []

    async def start(self, client=None, **kwargs):
        client = client or Embeddings()
        instance = EmbeddingRagSubsystem(client, **kwargs)
        self.instances.append((instance, client))
        self.assertIsInstance(await instance.start(HostContext()), Ready)
        return instance, client

    async def asyncTearDown(self):
        for instance, client in reversed(self.instances):
            client.release.set()
            self.assertIsInstance(await instance.stop(StopOptions(2000)), Stopped)

    async def test_semantic_ranking_sources_filters_and_request_deduplication(self):
        client = Embeddings({"无障碍通道靠近南门": [3.0, 4.0], "预算上限为三千元": [-1.0, 0.0],
                             "轮椅参与者如何进入": [0.0, 2.0]})
        module, _ = await self.start(client)
        stored = await module.ingest(write("w1", material("access", "无障碍通道靠近南门"),
                                          material("budget", "预算上限为三千元", "finance")))
        self.assertEqual(stored.report.payload.value.index_version, 2)
        request = query("q1", "轮椅参与者如何进入", top_k=2)
        result = await module.retrieve(request)
        value = result.report.payload.value
        self.assertEqual([item.material_id for item in value.items], ["access", "budget"])
        self.assertAlmostEqual(value.items[0].score, 0.8)
        self.assertEqual(value.items[0].text, "无障碍通道靠近南门")
        self.assertEqual(value.items[0].source.source_id, "handbook")
        self.assertEqual(value.items[0].locator.end, len(value.items[0].text))
        self.assertEqual(value.score_kind, "embedding_cosine; higher is more relevant")
        self.assertEqual(module.sample(10).snapshot.domain_state.retrieval_backend, "embedding_cosine")
        self.assertEqual(await module.retrieve(request), result)
        self.assertEqual(len(client.calls), 2)
        filtered = await module.retrieve(query("q2", "轮椅参与者如何进入",
                                               filters=RetrievalFilters(source_ids=("finance",))))
        self.assertEqual([item.material_id for item in filtered.report.payload.value.items], ["budget"])
        duplicate = await module.ingest(write("w2", material("access", "无障碍通道靠近南门")))
        self.assertEqual(duplicate.report.payload.value.existing_material_ids, ("access",))
        self.assertFalse(duplicate.report.payload.effects.commit_applied)
        self.assertEqual(len(client.calls), 3)

    async def test_chunked_batches_and_reject_before_spending_when_capacity_full(self):
        module, client = await self.start(embedding_batch_size=2, max_chunks=3)
        first = await module.ingest(write("w1", material("long", "x" * 700)))
        self.assertEqual(first.report.payload.outcome, "succeeded")
        self.assertEqual([len(batch) for batch in client.calls], [2, 1])
        self.assertEqual([len(text) for batch in client.calls for text in batch], [256, 256, 188])
        second = await module.ingest(write("w2", material("extra", "hello")))
        self.assertEqual(second.report.payload.failure.code, "memory_capacity_exceeded")
        self.assertFalse(second.report.payload.effects.commit_applied)
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(module.sample(10).snapshot.domain_state.chunk_count, 3)

    async def test_concurrent_conflict_rechecked_after_embedding_without_partial_write(self):
        module, client = await self.start()
        client.gated_text = "first"
        first = asyncio.create_task(module.ingest(write("w1", material("same", "first"),
                                                       material("other", "must not publish"))))
        await asyncio.wait_for(client.entered.wait(), 1)
        second = await module.ingest(write("w2", material("same", "winner")))
        self.assertEqual(second.report.payload.outcome, "succeeded")
        client.release.set()
        failed = await first
        self.assertEqual(failed.report.payload.failure.code, "material_conflict")
        self.assertFalse(failed.report.payload.effects.commit_applied)
        state = module.sample(10).snapshot.domain_state
        self.assertEqual((state.material_count, state.chunk_count, state.visible_index_version), (1, 1, 2))
        items = (await module.retrieve(query("q1"))).report.payload.value.items
        self.assertEqual([(item.material_id, item.text) for item in items], [("same", "winner")])

    async def test_capacity_rechecked_after_concurrent_publication(self):
        module, client = await self.start(max_materials=1)
        client.gated_text = "first"
        first = asyncio.create_task(module.ingest(write("w1", material("a", "first"))))
        await asyncio.wait_for(client.entered.wait(), 1)
        await module.ingest(write("w2", material("b", "second")))
        client.release.set()
        failed = await first
        self.assertEqual(failed.report.payload.failure.code, "memory_capacity_exceeded")
        self.assertFalse(failed.report.payload.effects.commit_applied)
        self.assertEqual(module.sample(10).snapshot.domain_state.material_count, 1)

    async def test_retrieval_captures_index_before_query_embedding_wait(self):
        module, client = await self.start()
        await module.ingest(write("w1", material("old", "already visible")))
        client.gated_text = "question"
        retrieval = asyncio.create_task(module.retrieve(query("q1", "question")))
        await asyncio.wait_for(client.entered.wait(), 1)
        await module.ingest(write("w2", material("new", "just published")))
        client.release.set()
        value = (await retrieval).report.payload.value
        self.assertEqual(value.index_version, 2)
        self.assertEqual([item.material_id for item in value.items], ["old"])
        self.assertEqual(module.sample(10).snapshot.domain_state.visible_index_version, 3)

    async def test_malformed_provider_vectors_cannot_publish(self):
        malformed = ([[1.0], [2.0]], [[]], [[float("nan"), 0]], [[True, 1.0]],
                     [[0.0, 0.0]], [[1.0] * 5], [["1", 0.0]])
        for index, vectors in enumerate(malformed):
            with self.subTest(vectors=vectors):
                module, client = await self.start(max_vector_dimensions=4)
                client.raw = vectors
                result = await module.ingest(write(f"w{index}", material("m", "text")))
                self.assertEqual(result.report.payload.failure.code, "provider_error")
                self.assertFalse(result.report.payload.effects.commit_applied)
                self.assertEqual(module.sample(10).snapshot.domain_state.visible_index_version, 1)

    async def test_dimension_changes_between_batches_and_queries_are_failures(self):
        client = Embeddings({"x" * 256: [1.0, 0.0], "y": [1.0, 0.0, 0.0], "wrong": [1.0]})
        module, _ = await self.start(client, embedding_batch_size=1)
        failed = await module.ingest(write("w1", material("m", "x" * 256 + "y")))
        self.assertEqual(failed.report.payload.failure.code, "provider_error")
        self.assertEqual(module.sample(10).snapshot.domain_state.chunk_count, 0)
        await module.ingest(write("w2", material("m2", "good")))
        failed = await module.retrieve(query("q1", "wrong"))
        self.assertEqual(failed.report.payload.failure.code, "provider_error")
        self.assertEqual(module.sample(10).snapshot.domain_state.chunk_count, 1)

    async def test_provider_failure_is_retained_without_lexical_fallback(self):
        module, client = await self.start()
        await module.ingest(write("w1", material("m", "exact query")))
        client.error = ConnectionError("Provider unavailable")
        request = query("q1", "exact query")
        result = await module.retrieve(request)
        self.assertEqual(result.report.payload.failure.code, "provider_error")
        self.assertIsNone(result.report.payload.value)
        module.ack_reports((result.report.ref,))
        client.error = None
        self.assertEqual(await module.retrieve(request), result)
        self.assertEqual(len(client.calls), 2)

    async def test_cancelled_waiter_does_not_cancel_original_embedding_or_reissue(self):
        module, client = await self.start()
        client.gated_text = "text"
        request = write("w1", material("m", "text"))
        waiter = asyncio.create_task(module.ingest(request))
        await asyncio.wait_for(client.entered.wait(), 1)
        self.assertEqual(module.sample(10).snapshot.active_requests[0].state, "running")
        waiter.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiter
        client.release.set()
        result = await module.ingest(request)
        self.assertIsInstance(result, Completed)
        self.assertEqual(result.report.payload.outcome, "succeeded")
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(len(module.sample(10).reports), 1)

    async def test_result_budget_preserves_complete_excerpts_and_blocks_large_write_commit(self):
        module, _ = await self.start(limits=Limits(max_report_bytes=4096))
        await module.ingest(write("w1", material("m", "资料" * 2000)))
        result = await module.retrieve(query("q1", top_k=20))
        self.assertEqual(result.report.payload.outcome, "succeeded")
        self.assertTrue(result.report.payload.value.truncated)
        self.assertTrue(result.report.payload.value.items)
        self.assertLessEqual(len(encode(result.report)), 4096)
        for item in result.report.payload.value.items:
            self.assertEqual(len(item.text), item.locator.end - item.locator.start)
        other, _ = await self.start(limits=Limits(max_report_bytes=4096))
        materials = tuple(material(str(i) + "x" * 120, "some text") for i in range(16))
        failed = await other.ingest(write("w2", *materials))
        self.assertEqual(failed.report.payload.failure.code, "result_too_large")
        self.assertFalse(failed.report.payload.effects.commit_applied)
        self.assertEqual(other.sample(10).snapshot.domain_state.chunk_count, 0)


if __name__ == "__main__":
    unittest.main()
