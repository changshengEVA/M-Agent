import asyncio
import threading
import unittest
from dataclasses import dataclass, replace

from m_agent.adapters.speech import SimulatedSpeechAdapter, SpeechCompletion
from m_agent.contracts.data import (Accepted, CapabilityDescriptor, CapabilityRequest, Completed, Failed,
    Incomplete, InputSource, Limits, MemoryMaterial, MemoryWriteArguments, Pending,
    Ready, Rejected, ReportRef, RequestRef, RetrievalArguments, RetrievalFilters,
    SourceRef, SpeechArguments, StopOptions, Stopped, TimeArguments, UserTextInput, WaitOptions,
    ProtocolError, Registered, ResultPayload, SchemaRef, SubsystemDescriptor)
from m_agent.contracts.interfaces import HostContext
from m_agent.contracts.validation import builtin_schemas, encode
from m_agent.registry import SubsystemRegistry
from m_agent.subsystems.base import BaseSubsystem
from m_agent.subsystems.execution.speech import SpeechSubsystem
from m_agent.subsystems.execution.time_query import TimeQuerySubsystem
from m_agent.subsystems.memory.simple_rag import SimpleRagSubsystem
from m_agent.subsystems.perception.user_text import UserTextSubsystem


async def eventually(predicate):
    async def poll():
        while not predicate():
            await asyncio.sleep(0.001)
    await asyncio.wait_for(poll(), 2)


def material(mid="m1", text="系统记忆支持检索和长期活动"):
    return MemoryMaterial(mid, text, SourceRef("notes", "Research notes"))


def write(rid, *materials):
    return CapabilityRequest(rid, "rag.ingest", MemoryWriteArguments(tuple(materials)))


def query(rid, text="记忆", **kwargs):
    return CapabilityRequest(rid, "rag.retrieve", RetrievalArguments(text, **kwargs))


class SubsystemTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.instances = []

    async def start(self, instance, adapter=None):
        context = HostContext(adapters={"speech": adapter} if adapter else {})
        self.instances.append(instance)
        result = await instance.start(context)
        self.assertIsInstance(result, Ready, result)
        return instance, context

    async def asyncTearDown(self):
        for instance in reversed(self.instances):
            result = await instance.stop(StopOptions(1000, "cancel"))
            self.assertIsInstance(result, Stopped, result)

    async def test_input_admission_deduplication_and_acknowledgement(self):
        module = UserTextSubsystem()
        event = UserTextInput("u1", "hello", InputSource("test", "session"))
        self.assertEqual(module.accept(event).error.code, "not_ready")
        await self.start(module)
        receipt = module.accept(event)
        self.assertIsInstance(receipt, Accepted)
        self.assertEqual(module.accept(event), receipt)
        self.assertEqual(module.accept(replace(event, text="different")).error.code, "id_conflict")
        self.assertIsInstance(module.accept(replace(event, input_id="u2")), Accepted)
        first = module.sample(1)
        self.assertTrue(first.has_more)
        self.assertEqual(first.reports, module.sample(1).reports)
        report = first.reports[0]
        foreign = replace(report.ref, instance_id="foreign")
        self.assertEqual(module.ack_reports((report.ref, foreign)).error.code, "instance_mismatch")
        self.assertEqual(module.sample(1).reports[0], report)
        statuses = module.ack_reports((report.ref, report.ref)).items
        self.assertEqual(len(statuses), 1)
        self.assertEqual(statuses[0].status, "acked")
        self.assertEqual(module.ack_reports((report.ref,)).items[0].status, "already_acked")
        self.assertEqual(module.accept(event), receipt)
        self.assertEqual(module.get_request(receipt.receipt.request_ref).value.result_report, report)

    async def test_custom_schema_and_structural_registration_can_be_called(self):
        @dataclass(frozen=True)
        class EchoArguments:
            text: str

        @dataclass(frozen=True)
        class EchoValue:
            text: str

        schemas = builtin_schemas()
        schemas.register(SchemaRef("EchoArguments"), EchoArguments)
        schemas.register(SchemaRef("EchoValue"), EchoValue)

        class EchoSubsystem(BaseSubsystem):
            def __init__(self):
                cap = CapabilityDescriptor("echo", "Return the submitted text", "call", "direct",
                                           SchemaRef("EchoArguments"), SchemaRef("EchoValue"),
                                           default_wait_ms=100, max_wait_ms=1000)
                super().__init__(SubsystemDescriptor("execution.echo", "echo-instance", "execution", (cap,)), schemas=schemas)
            async def call(self, request, wait=WaitOptions()):
                return await self._direct(request, "echo", wait)
            async def _execute(self, record):
                self._finish(record, ResultPayload("succeeded", EchoValue(record.arguments.text)))

        registry = SubsystemRegistry(schemas)
        module = EchoSubsystem()
        self.assertIsInstance(registry.register_execution(module), Registered)
        await self.start(module)
        result = await registry.get("execution.echo").call(CapabilityRequest("e1", "echo", EchoArguments("hello")))
        self.assertEqual(result.report.payload.value, EchoValue("hello"))

    async def test_concurrent_direct_duplicates_execute_once(self):
        class CountingTime(TimeQuerySubsystem):
            calls = 0
            async def _execute(self, record):
                self.calls += 1
                await asyncio.sleep(0)
                await super()._execute(record)
        module, _ = await self.start(CountingTime())
        request = CapabilityRequest("same", "clock.now", TimeArguments())
        results = await asyncio.gather(*(module.call(request) for _ in range(8)))
        self.assertEqual(module.calls, 1)
        self.assertTrue(all(result == results[0] for result in results))

    async def test_capacity_ack_frees_report_slot_but_not_request_identity(self):
        limits = Limits(max_pending_reports=1, max_retained_requests=2, max_inflight_requests=1)
        module, _ = await self.start(UserTextSubsystem(limits=limits))
        def event(rid):
            return UserTextInput(rid, "hello", InputSource("test", "session"))
        module.accept(event("u1"))
        self.assertEqual(module.accept(event("u2")).error.code, "capacity_exceeded")
        module.ack_reports(tuple(item.ref for item in module.sample(1).reports))
        self.assertIsInstance(module.accept(event("u2")), Accepted)
        module.ack_reports(tuple(item.ref for item in module.sample(1).reports))
        self.assertEqual(module.accept(event("u3")).error.code, "capacity_exceeded")
        self.assertIsInstance(module.accept(event("u1")), Accepted)

    async def test_time_result_retained_across_ack_and_stop(self):
        module, context = await self.start(TimeQuerySubsystem())
        self.assertIsInstance(await module.start(context), Ready)
        self.assertIsInstance(await module.start(HostContext(config={"default_timezone": "UTC"})), Failed)
        request = CapabilityRequest("t1", "clock.now", TimeArguments())
        first = await module.call(request)
        self.assertIsInstance(first, Completed)
        self.assertEqual(first.report.payload.value.timezone, "UTC")
        module.ack_reports((first.report.ref,))
        await module.stop(StopOptions(1000))
        self.assertEqual(await module.call(request), first)
        self.assertEqual((await module.call(replace(request, request_id="t2"))).error.code, "stopping")
        self.assertEqual(module.get_request(replace(RequestRef("execution.time", module.descriptor.instance_id, "t1"),
                                                   instance_id="old-instance")).error.code, "instance_mismatch")

    async def test_invalid_types_waits_and_timezones_do_not_create_requests(self):
        module, _ = await self.start(TimeQuerySubsystem())
        request = CapabilityRequest("t1", "clock.now", TimeArguments("not/a/timezone"))
        self.assertEqual((await module.call(request)).error.code, "invalid_argument")
        self.assertEqual((await module.call(replace(request, arguments=TimeArguments()), WaitOptions(True))).error.code, "invalid_argument")
        self.assertEqual((await module.call(replace(request, arguments={"timezone": "UTC"}))).error.code, "invalid_argument")
        self.assertEqual(len(module.sample(1).reports), 0)

    async def test_direct_timeout_keeps_original_work_and_retry_result(self):
        class GatedMemory(SimpleRagSubsystem):
            async def _ingest(self, record):
                await self.gate.wait()
                await super()._ingest(record)
        module = GatedMemory()
        module.gate = asyncio.Event()
        await self.start(module)
        request = write("w1", material())
        pending = await module.ingest(request, WaitOptions(1))
        self.assertIsInstance(pending, Pending)
        self.assertIsNone(module.get_request(pending.request_ref).value.result_report)
        module.gate.set()
        result = await module.ingest(request, WaitOptions(1000))
        self.assertEqual(result.report.payload.outcome, "succeeded")
        self.assertEqual(result.report.payload.value.index_version, 2)
        self.assertEqual(await module.ingest(request), result)
        self.assertEqual(len(module.sample(10).reports), 1)

    async def test_cancelling_the_waiter_does_not_cancel_the_owned_request(self):
        class GatedMemory(SimpleRagSubsystem):
            async def _ingest(self, record):
                self.entered.set()
                await self.gate.wait()
                await super()._ingest(record)
        module = GatedMemory()
        module.entered, module.gate = asyncio.Event(), asyncio.Event()
        await self.start(module)
        request = write("w1", material())
        waiter = asyncio.create_task(module.ingest(request))
        await asyncio.wait_for(module.entered.wait(), 1)
        waiter.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiter
        module.gate.set()
        result = await module.ingest(request)
        self.assertEqual(result.report.payload.outcome, "succeeded")
        self.assertEqual(result.report.payload.value.index_version, 2)

    async def test_memory_batch_conflict_does_not_publish_partial_materials(self):
        module, _ = await self.start(SimpleRagSubsystem())
        first = await module.ingest(write("w1", material()))
        duplicate = await module.ingest(write("w2", material()))
        self.assertFalse(duplicate.report.payload.effects.commit_applied)
        self.assertEqual(first.report.payload.value.index_version, duplicate.report.payload.value.index_version)
        conflict = await module.ingest(write("w3", material("m2", "uncommitted"), material("m1", "changed")))
        self.assertEqual(conflict.report.payload.failure.code, "material_conflict")
        result = await module.retrieve(query("q1", "uncommitted"))
        self.assertEqual(result.report.payload.value.items, ())
        self.assertEqual(module.sample(10).snapshot.domain_state.material_count, 1)

    async def test_concurrent_writers_do_not_overwrite_same_material(self):
        module, _ = await self.start(SimpleRagSubsystem())
        replies = await asyncio.gather(module.ingest(write("w1", material("same", "first"))),
                                       module.ingest(write("w2", material("same", "second"))))
        self.assertEqual(sorted(reply.report.payload.outcome for reply in replies), ["failed", "succeeded"])
        self.assertEqual(module.sample(10).snapshot.domain_state.material_count, 1)
        self.assertEqual(module.sample(10).snapshot.domain_state.visible_index_version, 2)

    async def test_memory_retrieval_sources_filters_and_old_request_version(self):
        module, _ = await self.start(SimpleRagSubsystem())
        await module.ingest(write("w1", material()))
        result = await module.retrieve(query("q1"))
        value = result.report.payload.value
        self.assertTrue(value.items)
        item = value.items[0]
        self.assertEqual(item.source.source_id, "notes")
        self.assertEqual(item.text, material().text[item.locator.start:item.locator.end])
        await module.ingest(write("w2", material("m2", "更多记忆")))
        self.assertEqual(await module.retrieve(query("q1")), result)
        filtered = await module.retrieve(query("q2", filters=RetrievalFilters(source_ids=("absent",))))
        self.assertEqual(filtered.report.payload.outcome, "succeeded")
        self.assertEqual(filtered.report.payload.value.items, ())
        self.assertEqual((await module.retrieve(query("q3", top_k=True))).error.code, "invalid_argument")
        self.assertEqual((await module.retrieve(query("q4", filters=RetrievalFilters(material_ids=())))).error.code, "invalid_argument")
        self.assertEqual((await module.retrieve(query("q5", filters={"unknown": True}))).error.code, "invalid_argument")

    async def test_retrieval_uses_one_index_snapshot_while_writes_publish(self):
        class GatedRanking(SimpleRagSubsystem):
            def _rank(self, arguments, chunks):
                self.entered.set()
                if not self.release.wait(2):
                    raise RuntimeError("Test gate not released")
                return super()._rank(arguments, chunks)
        module = GatedRanking()
        module.entered, module.release = threading.Event(), threading.Event()
        await self.start(module)
        await module.ingest(write("w1", material()))
        retrieval = asyncio.create_task(module.retrieve(query("q1")))
        try:
            self.assertTrue(await asyncio.to_thread(module.entered.wait, 1))
            await module.ingest(write("w2", material("m2", "记忆变化")))
        finally:
            module.release.set()
        result = await retrieval
        self.assertEqual(result.report.payload.value.index_version, 2)
        self.assertEqual({item.material_id for item in result.report.payload.value.items}, {"m1"})
        self.assertEqual(module.sample(10).snapshot.domain_state.visible_index_version, 3)

    async def test_retrieval_truncates_complete_chunks_to_report_budget(self):
        module, _ = await self.start(SimpleRagSubsystem(limits=Limits(max_report_bytes=4096)))
        await module.ingest(write("w1", material(text="记忆" * 2000)))
        result = await module.retrieve(query("q1", top_k=20))
        self.assertEqual(result.report.payload.outcome, "succeeded")
        self.assertTrue(result.report.payload.value.truncated)
        self.assertTrue(result.report.payload.value.items)
        for item in result.report.payload.value.items:
            self.assertEqual(len(item.text), item.locator.end - item.locator.start)

    async def test_speech_duplicate_and_reserved_terminal_slot(self):
        adapter = SimulatedSpeechAdapter(playback_ms=10)
        module, _ = await self.start(SpeechSubsystem(limits=Limits(max_pending_reports=1)), adapter)
        request = CapabilityRequest("s1", "speech.speak", SpeechArguments("hello"))
        first = module.submit(request)
        self.assertEqual(module.submit(request), first)
        self.assertEqual(module.submit(replace(request, arguments=SpeechArguments("changed"))).error.code, "id_conflict")
        self.assertEqual(module.submit(replace(request, request_id="s2")).error.code, "capacity_exceeded")
        await eventually(lambda: module.get_request(first.receipt.request_ref).value.result_report is not None)
        report = module.sample(1).reports[0]
        self.assertEqual(report.payload.outcome, "succeeded")
        self.assertTrue(report.payload.effects.output_stopped_confirmed)
        self.assertEqual(len(adapter._results), 1)
        module.ack_reports((report.ref,))
        self.assertEqual(module.submit(request), first)

    async def test_queued_and_running_speech_cancel_with_real_terminal_feedback(self):
        module, _ = await self.start(SpeechSubsystem(), SimulatedSpeechAdapter(playback_ms=100))
        first = module.submit(CapabilityRequest("s1", "speech.speak", SpeechArguments("first")))
        second = module.submit(CapabilityRequest("s2", "speech.speak", SpeechArguments("second")))
        queued = module.cancel(second.receipt.operation_ref)
        self.assertEqual(queued.snapshot.request.state, "cancelled")
        await eventually(lambda: module.get_operation(first.receipt.operation_ref).value.request.state == "running")
        requested = module.cancel(first.receipt.operation_ref)
        self.assertEqual(requested.status, "accepted")
        self.assertEqual(requested.snapshot.request.state, "running")
        self.assertEqual(module.cancel(first.receipt.operation_ref).status, "already_requested")
        await eventually(lambda: module.get_request(first.receipt.request_ref).value.result_report is not None)
        self.assertEqual(module.get_request(first.receipt.request_ref).value.state, "cancelled")
        self.assertEqual(module.cancel(first.receipt.operation_ref).status, "already_finished")

    async def test_large_adapter_failure_retains_effects_with_bounded_report(self):
        class FailingAdapter(SimulatedSpeechAdapter):
            async def speak(self, operation_ref, text, stop, progress):
                return SpeechCompletion("failed", True, False, True, 5, 10,
                                        ProtocolError("provider_error", "failure" * 10000, (("detail", "x" * 10000),)))
        module, _ = await self.start(SpeechSubsystem(limits=Limits(max_report_bytes=4096)), FailingAdapter())
        receipt = module.submit(CapabilityRequest("s1", "speech.speak", SpeechArguments("hello"))).receipt
        await eventually(lambda: module.get_request(receipt.request_ref).value.result_report is not None)
        report = module.get_request(receipt.request_ref).value.result_report
        self.assertEqual(report.payload.outcome, "failed")
        self.assertTrue(report.payload.effects.output_stopped_confirmed)
        self.assertEqual(report.payload.effects.confirmed_played_ms, 5)
        self.assertLessEqual(len(encode(report)), 4096)

    async def test_completion_can_win_after_cancel_request(self):
        class CompletingAdapter(SimulatedSpeechAdapter):
            async def speak(self, operation_ref, text, stop, progress):
                self.entered.set()
                await self.release.wait()
                return SpeechCompletion("succeeded", True, True, True, 10, 10)
        adapter = CompletingAdapter()
        adapter.entered, adapter.release = asyncio.Event(), asyncio.Event()
        module, _ = await self.start(SpeechSubsystem(), adapter)
        receipt = module.submit(CapabilityRequest("s1", "speech.speak", SpeechArguments("hello"))).receipt
        await asyncio.wait_for(adapter.entered.wait(), 1)
        module.cancel(receipt.operation_ref)
        adapter.release.set()
        await eventually(lambda: module.get_request(receipt.request_ref).value.result_report is not None)
        result = module.get_request(receipt.request_ref).value.result_report.payload
        self.assertEqual(result.outcome, "succeeded")
        self.assertTrue(result.effects.cancel_requested)

    async def test_unknown_speech_blocks_next_output_until_reconciled(self):
        class UncertainAdapter(SimulatedSpeechAdapter):
            calls = 0
            confirmed = False
            async def speak(self, operation_ref, text, stop, progress):
                self.calls += 1
                if self.calls == 1:
                    raise ConnectionError("Player connection lost")
                return SpeechCompletion("succeeded", True, True, True, 10, 10)
            async def reconcile(self, operation_ref):
                if self.confirmed:
                    return SpeechCompletion("failed", None, None, True, None)
                return None
        adapter = UncertainAdapter()
        module, _ = await self.start(SpeechSubsystem(), adapter)
        first = module.submit(CapabilityRequest("s1", "speech.speak", SpeechArguments("first"))).receipt
        second = module.submit(CapabilityRequest("s2", "speech.speak", SpeechArguments("second"))).receipt
        try:
            await eventually(lambda: module.get_request(first.request_ref).value.knowledge == "unknown")
            self.assertEqual(adapter.calls, 1)
            self.assertEqual(module.get_request(second.request_ref).value.state, "queued")
            incomplete = await module.stop(StopOptions(1))
            self.assertIsInstance(incomplete, Incomplete)
            self.assertEqual(incomplete.uncertain_request_refs, (first.request_ref,))
        finally:
            adapter.confirmed = True
        self.assertIsInstance(await module.stop(StopOptions(1000)), Stopped)
        self.assertEqual(adapter.calls, 2)
        self.assertEqual(module.get_request(first.request_ref).value.result_report.payload.failure.code, "playback_unverified")

    async def test_stop_timeout_does_not_report_stopped_and_can_upgrade_to_cancel(self):
        module, _ = await self.start(SpeechSubsystem(), SimulatedSpeechAdapter(playback_ms=200))
        request = CapabilityRequest("s1", "speech.speak", SpeechArguments("hello"))
        receipt = module.submit(request).receipt
        self.assertIsInstance(await module.stop(StopOptions(1)), Incomplete)
        self.assertEqual(module.sample(1).snapshot.lifecycle, "stopping")
        self.assertEqual(module.submit(replace(request, request_id="s2")).error.code, "stopping")
        self.assertIsInstance(await module.stop(StopOptions(1000, "cancel")), Stopped)
        self.assertEqual(module.get_request(receipt.request_ref).value.state, "cancelled")
        self.assertTrue(module.sample(1).reports)

    async def test_device_ownership_and_start_stop_race(self):
        first, _ = await self.start(SpeechSubsystem(), SimulatedSpeechAdapter())
        second = SpeechSubsystem("execution.speech.second")
        self.instances.append(second)
        result = await second.start(HostContext(adapters={"speech": SimulatedSpeechAdapter()}))
        self.assertIsInstance(result, Failed)
        self.assertEqual(result.error.code, "device_busy")
        self.assertEqual(first.sample(1).snapshot.lifecycle, "ready")

        class SlowStart(TimeQuerySubsystem):
            async def _initialize(self):
                self.entered.set()
                await self.release.wait()
                await super()._initialize()
        module = SlowStart()
        module.entered, module.release = asyncio.Event(), asyncio.Event()
        self.instances.append(module)
        starting = asyncio.create_task(module.start(HostContext()))
        await asyncio.wait_for(module.entered.wait(), 1)
        stopping = asyncio.create_task(module.stop(StopOptions(1000)))
        await asyncio.sleep(0)
        module.release.set()
        self.assertIsInstance(await starting, Failed)
        self.assertIsInstance(await stopping, Stopped)
        self.assertEqual(module.sample(1).snapshot.lifecycle, "stopped")


if __name__ == "__main__":
    unittest.main()
