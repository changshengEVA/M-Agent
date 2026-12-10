"""Lifecycle and failure isolation through public host/protocol boundaries."""
import asyncio
import unittest
from dataclasses import replace
from datetime import timedelta

from integration_support import (Barrier, ControlledSpeechAdapter, IntegratedHarness,
                                 advance, reach, turns)
from m_agent.clock import ManualClock
from m_agent.contracts.control import AttentionPatch, AttentionRule, CenterConfig, DataFlowRule
from m_agent.contracts.data import (CapabilityRequest, InputSource, Limits, ProtocolError,
    Rejected, StopOptions, TimeArguments, UserTextInput)
from m_agent.contracts.interfaces import HostContext
from m_agent.contracts.workspace import WorkspaceError, WorkspaceLimits
from m_agent.control.center import ControlCenter
from m_agent.registry import SubsystemRegistry
from m_agent.subsystems.execution.time_query import TimeQuerySubsystem
from m_agent.subsystems.memory.simple_rag import SimpleRagSubsystem
from m_agent.workspace.store import WorkspaceStore


class GatedStartTime(TimeQuerySubsystem):
    def __init__(self):
        super().__init__()
        self.gate = Barrier()
        self.initializations = 0

    async def _initialize(self):
        self.initializations += 1
        await self.gate.wait()
        await super()._initialize()


class SourceFaultTime(TimeQuerySubsystem):
    fault = False
    mismatch = False

    def sample(self, max_reports):
        if self.fault:
            raise OSError('sample temporarily unavailable')
        batch = super().sample(max_reports)
        return replace(batch, instance_id='another-instance') if self.mismatch else batch


class SlowAdmissionTime(TimeQuerySubsystem):
    def __init__(self):
        super().__init__()
        self.gate = Barrier()
        self.calls = 0

    async def call(self, request, wait=None):
        from m_agent.contracts.data import WaitOptions
        self.calls += 1
        await self.gate.wait()
        return await super().call(request, wait or WaitOptions())

    def release_all(self):
        self.gate.open()


class ControlBoundaryTests(IntegratedHarness, unittest.IsolatedAsyncioTestCase):
    async def test_start_shared_stop_wins_and_late_start_never_reopens(self):
        clock = ManualClock()
        source = GatedStartTime()
        registry = SubsystemRegistry()
        registry.register_execution(source)
        center = ControlCenter(registry, {'execution.time': HostContext(clock=clock)}, clock=clock,
                               config=CenterConfig(auto_pump=False))
        first = asyncio.create_task(center.start())
        second = asyncio.create_task(center.start())
        await turns()
        self.assertTrue(source.gate.entered.is_set())
        self.assertEqual(source.initializations, 1)
        stop = asyncio.create_task(center.stop(StopOptions(100, 'cancel')))
        await turns()
        refused = await center.gateway.invoke('execution.time', CapabilityRequest('closed', 'clock.now', TimeArguments()))
        self.assertIsInstance(refused.subsystem_reply, Rejected)
        source.gate.open()
        for _ in range(20):
            clock.advance(.1)
            await turns()
            if stop.done() and first.done() and second.done():
                break
        self.assertNotEqual((await first).phase, 'running')
        self.assertNotEqual((await second).phase, 'running')
        for _ in range(20):
            clock.advance(.1)
            await turns()
            if center.phase == 'stopped':
                break
        self.assertEqual(center.phase, 'stopped')
        self.assertEqual(source.sample(1).snapshot.lifecycle, 'stopped')
        self.assertEqual((await center.start()).error, 'lifecycle_conflict')

    async def test_actual_ready_limits_reject_insufficient_result_capacity(self):
        clock = ManualClock()
        registry = SubsystemRegistry()
        source = TimeQuerySubsystem(limits=Limits(max_report_bytes=8192))
        registry.register_execution(source)
        center = ControlCenter(registry, {'execution.time': HostContext(clock=clock)}, clock=clock,
            workspace=WorkspaceStore(WorkspaceLimits(max_inbox_bytes=4096)), config=CenterConfig(auto_pump=False))
        result = await center.start()
        self.assertIn('insufficient_result_capacity', result.error)
        for _ in range(20):
            clock.advance(.1)
            await turns()
            if center.phase == 'stopped':
                break
        self.assertEqual(center.phase, 'stopped')
        self.assertEqual(center.effective_limits['execution.time'].max_report_bytes, 8192)

    async def test_bad_binding_and_non_single_hop_fail_before_start(self):
        for rule in (DataFlowRule('bad', 'retrieve', bindings=(('memory.rag', 'missing'),)),
                     DataFlowRule('loop', 'retrieve', source_category='memory')):
            registry = SubsystemRegistry()
            source = SimpleRagSubsystem()
            registry.register_memory(source)
            center = ControlCenter(registry, {'memory.rag': HostContext()}, config=CenterConfig(rules=(rule,)))
            result = await center.start()
            self.assertEqual(result.phase, 'created')
            self.assertIsNotNone(result.error)
            self.assertEqual(source.sample(1).snapshot.lifecycle, 'registered')

    async def test_source_failure_and_identity_mismatch_keep_stale_observation(self):
        source = SourceFaultTime()
        await self.new_center(modules=[source])
        good = self.center.get_latest_pss()
        source.fault = True
        for _ in range(6):
            await advance(self.center, self.clock)
        stale = self.center.get_latest_pss().sources[0]
        self.assertEqual(stale.state, 'cached')
        self.assertTrue(stale.stale)
        self.assertEqual(stale.last_success_at, good.sources[0].last_success_at)
        source.fault = False
        source.mismatch = True
        await advance(self.center, self.clock)
        self.assertIn('identity', self.center.get_latest_pss().sources[0].error)
        source.mismatch = False
        await advance(self.center, self.clock)
        self.assertEqual(self.center.get_latest_pss().sources[0].state, 'fresh')

    async def test_duplicate_query_does_not_retry_successful_ack(self):
        await self.new_center()
        reply = self.submit('确认只做一次')
        await reach(self.center, self.clock, lambda: self.center.workspace.requests[reply.request_ref].result_ref is not None)
        ref = self.center.workspace.requests[reply.request_ref].result_ref
        attempts = self.center.entry_for(ref).ack_attempts
        for _ in range(5):
            self.center.gateway.get_request(reply.request_ref)
            await advance(self.center, self.clock)
        self.assertEqual(self.center.entry_for(ref).ack_attempts, attempts)

    async def test_conflicting_report_rejected_without_replacing_owned_evidence(self):
        await self.new_center()
        reply = self.submit('原始证据')
        await reach(self.center, self.clock, lambda: self.center.workspace.requests[reply.request_ref].result_ref is not None)
        ref = self.center.workspace.requests[reply.request_ref].result_ref
        original = self.center.entry_for(ref)
        conflicting = replace(original.report, sequence=original.report.sequence + 1)
        self.assertIsNone(self.center.receive(conflicting))
        self.assertEqual(self.center.entry_for(ref).report, original.report)
        self.assertEqual(self.center.entry_for(ref).ack_attempts, original.ack_attempts)

    async def test_attention_expiry_is_versioned_and_patch_atomic(self):
        await self.new_center()
        config = self.center.update_attention(AttentionPatch((AttentionRule('execution.speech',
            min_interval_ms=100, expires_at=self.clock.now() + timedelta(seconds=.2)),)), 1)
        with self.assertRaises(WorkspaceError):
            self.center.update_attention(AttentionPatch((AttentionRule('missing'),)), config.version)
        self.assertEqual(self.center.attention.config, config)
        await advance(self.center, self.clock, .2)
        self.assertEqual(self.center.attention.config.rules, ())
        self.assertEqual(self.center.attention.config.version, config.version + 1)

    async def test_automatic_pump_obeys_manual_slots_without_flow_convergence(self):
        await self.new_center(config=CenterConfig(auto_pump=True))
        before = len(self.center.frames)
        self.clock.advance(.1)
        await turns()
        self.assertGreater(len(self.center.frames), before)
        self.assertEqual(self.center.frames[-1].monotonic, .1)

    async def test_cancelled_waiter_before_admission_keeps_task_and_reservation(self):
        source = SlowAdmissionTime()
        await self.new_center(modules=[source])
        request = CapabilityRequest('before-admission', 'clock.now', TimeArguments())
        waiter = asyncio.create_task(self.center.gateway.invoke('execution.time', request))
        await turns()
        self.assertTrue(source.gate.entered.is_set())
        ref = next(iter(self.center.workspace.requests))
        waiter.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiter
        for _ in range(5):
            await advance(self.center, self.clock)
        self.assertIn(ref, self.center.workspace.reservations)
        self.assertEqual(self.center.workspace.requests[ref].status, 'dispatching')
        self.assertIsInstance(self.center.gateway.get_request(ref).subsystem_reply, Rejected)
        self.assertFalse(self.center.gateway.tasks[ref].done())
        self.assertEqual(source.calls, 1)
        source.gate.open()
        await reach(self.center, self.clock, lambda: self.center.workspace.requests[ref].result_ref is not None)
        self.assertEqual(source.calls, 1)
        self.assertEqual(self.center.workspace.requests[ref].dispatch_count, 1)
