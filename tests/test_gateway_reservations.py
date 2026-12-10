"""Gateway reconciliation and reservations through the real center boundary."""

import asyncio
from dataclasses import replace
import unittest

from m_agent.contracts.control import CenterConfig
from m_agent.contracts.data import (Accepted, CapabilityRequest, Completed, Found,
    InputSource, ProtocolError, Rejected, SpeechArguments, TimeArguments,
    UserTextInput, WaitOptions)
from m_agent.contracts.workspace import WorkspaceLimits
from m_agent.subsystems.execution.speech import SpeechSubsystem
from m_agent.subsystems.execution.time_query import TimeQuerySubsystem
from m_agent.subsystems.perception.user_text import UserTextSubsystem
from m_agent.workspace.store import WorkspaceStore
from integration_support import GatedTime, IntegratedHarness, advance, reach, turns


class RejectOnceTime(TimeQuerySubsystem):
    """One confirmed pre-admission refusal; subsequent work uses the real worker."""
    def __init__(self):
        super().__init__()
        self.calls = []
        self.executions = 0
        self.inspect_reservation = None
        self.reservation_observations = []

    async def call(self, request, wait=WaitOptions()):
        self.calls.append(request.request_id)
        if self.inspect_reservation:
            self.reservation_observations.append(self.inspect_reservation(request.request_id))
        if len(self.calls) == 1:
            return Rejected(ProtocolError("busy", "One injected refusal before admission"))
        return await super().call(request, wait)

    async def _execute(self, record):
        self.executions += 1
        await super()._execute(record)


class RejectOnceText(UserTextSubsystem):
    def __init__(self):
        super().__init__()
        self.calls = 0

    def accept(self, input):
        self.calls += 1
        if self.calls == 1:
            return Rejected(ProtocolError("busy", "One injected refusal before admission"))
        return super().accept(input)


class LostReceiptSpeech(SpeechSubsystem):
    def __init__(self):
        super().__init__()
        self.calls = 0

    def submit(self, request):
        self.calls += 1
        reply = super().submit(request)
        if self.calls == 1 and isinstance(reply, Accepted):
            raise ConnectionError("Module accepted; transport lost the receipt")
        return reply


class WrongDirectIdentity(TimeQuerySubsystem):
    async def call(self, request, wait=WaitOptions()):
        reply = await super().call(request, wait)
        if isinstance(reply, Completed):
            return Completed(replace(reply.report, request_id="foreign-request"))
        return reply


class GatewayReservations(IntegratedHarness, unittest.IsolatedAsyncioTestCase):
    async def invoke(self, module, request):
        task = asyncio.create_task(self.center.gateway.invoke(module, request, WaitOptions(1000)))
        # Let cooperative direct work complete without forcing a sample race.
        await turns()
        await reach(self.center, self.clock, task.done)
        return task.result()

    async def test_confirmed_host_refusal_retry_reacquires_original_result_slot(self):
        module = RejectOnceTime()
        await self.new_center(modules=[module], config=CenterConfig(auto_pump=False, rules=()))
        module.inspect_reservation = lambda identity: any(ref.request_id == identity for ref in self.center.workspace.reservations)
        request = CapabilityRequest("same", "clock.now", TimeArguments("UTC"))
        first = await self.invoke(module.descriptor.subsystem_id, request)
        self.assertIsInstance(first.subsystem_reply, Rejected)
        self.assertEqual(len(self.center.workspace.reservations), 0)
        second = await self.invoke(module.descriptor.subsystem_id, request)
        self.assertIsInstance(second.subsystem_reply, Completed, second)
        self.assertEqual(first.request_ref, second.request_ref)
        self.assertEqual(module.calls, ["same", "same"])
        self.assertEqual(module.executions, 1)
        self.assertEqual(module.reservation_observations, [True, True])
        self.assertEqual(len(self.center.workspace.inbox), 1)
        self.assertEqual(self.center.workspace.requests[first.request_ref].dispatch_count, 2)

    async def test_rejected_retry_rechecks_capacity_before_dispatch(self):
        module = RejectOnceTime()
        store = WorkspaceStore(WorkspaceLimits(max_inbox_records=1))
        await self.new_center(modules=[module], workspace=store, config=CenterConfig(auto_pump=False, rules=()))
        request = CapabilityRequest("first", "clock.now", TimeArguments("UTC"))
        refused = await self.invoke(module.descriptor.subsystem_id, request)
        self.assertIsInstance(refused.subsystem_reply, Rejected)
        occupied = await self.invoke(module.descriptor.subsystem_id,
                                     CapabilityRequest("other", "clock.now", TimeArguments("UTC")))
        self.assertIsInstance(occupied.subsystem_reply, Completed)
        refused_again = await self.invoke(module.descriptor.subsystem_id, request)
        self.assertEqual(refused_again.gateway_error, "capacity_exceeded")
        self.assertEqual(module.calls, ["first", "other"])
        self.assertEqual(module.executions, 1)
        self.assertEqual(len(store.inbox), 1)

    async def test_input_rejection_retry_and_both_duplicate_receipt_paths(self):
        module = RejectOnceText()
        await self.new_center(modules=[module], config=CenterConfig(auto_pump=False, rules=()))
        value = UserTextInput("same", "保存这一条", InputSource("test", "retry"))
        first = self.center.gateway.accept_text(module.descriptor.subsystem_id, value)
        self.assertIsInstance(first.subsystem_reply, Rejected)
        self.assertEqual(len(self.center.workspace.reservations), 0)
        accepted = self.center.gateway.accept_text(module.descriptor.subsystem_id, value)
        repeated = self.center.gateway.accept_text(module.descriptor.subsystem_id, value)
        self.assertIsInstance(accepted.subsystem_reply, Accepted)
        self.assertEqual(repeated.subsystem_reply, accepted.subsystem_reply)
        await reach(self.center, self.clock, lambda: bool(self.center.workspace.inbox))
        terminal_duplicate = self.center.gateway.accept_text(module.descriptor.subsystem_id, value)
        self.assertIsInstance(terminal_duplicate.subsystem_reply, Accepted)
        self.assertEqual(terminal_duplicate.subsystem_reply, accepted.subsystem_reply)
        self.assertEqual(terminal_duplicate.delivery_state, "received")
        self.assertEqual(module.calls, 2)
        self.assertEqual(len(self.center.workspace.inbox), 1)
        self.assertEqual(len(self.center.workspace.requests), 1)

    async def test_lost_receipt_repeated_invoke_queries_original_without_reexecution(self):
        module = LostReceiptSpeech()
        await self.new_center(modules=[module], config=CenterConfig(auto_pump=False, rules=()))
        request = CapabilityRequest("one", "speech.say", SpeechArguments("会议在15点"))
        # Discover the registered capability instead of relying on a module name.
        request = replace(request, capability=module.descriptor.capabilities[0].name)
        first = await self.center.gateway.invoke(module.descriptor.subsystem_id, request)
        self.assertEqual(first.gateway_error, "acceptance_unknown")
        await turns()
        self.assertEqual(self.speech.starts, 1)
        second = await self.center.gateway.invoke(module.descriptor.subsystem_id, request)
        self.assertIsInstance(second.subsystem_reply, Found, second)
        self.assertEqual(first.request_ref, second.request_ref)
        self.assertEqual(module.calls, 1)
        self.assertEqual(self.speech.starts, 1)
        self.assertIsNotNone(self.center.workspace.requests[first.request_ref].operation_ref)
        self.speech.finish()
        await reach(self.center, self.clock, lambda: self.center.workspace.requests[first.request_ref].result_ref is not None)
        third = await self.center.gateway.invoke(module.descriptor.subsystem_id, request)
        self.assertIsInstance(third.subsystem_reply, Completed)
        self.assertEqual(sum(entry.report is not None for entry in self.center.workspace.inbox.values()), 1)
        self.assertEqual(module.calls, 1)

    async def test_foreign_direct_result_is_rejected_and_original_query_recovers(self):
        module = WrongDirectIdentity()
        await self.new_center(modules=[module], config=CenterConfig(auto_pump=False, rules=()))
        request = CapabilityRequest("original", "clock.now", TimeArguments("UTC"))
        result = await self.invoke(module.descriptor.subsystem_id, request)
        self.assertEqual(result.gateway_error, "result_identity_mismatch")
        self.assertEqual(len(self.center.workspace.inbox), 0)
        self.assertIn(result.request_ref, self.center.workspace.reservations)
        recovered = await self.center.gateway.invoke(module.descriptor.subsystem_id, request)
        self.assertIsInstance(recovered.subsystem_reply, Found)
        self.assertEqual(recovered.delivery_state, "received")
        self.assertEqual(len(self.center.workspace.inbox), 1)
        entry = next(iter(self.center.workspace.inbox.values()))
        self.assertEqual(entry.report.request_id, "original")

    async def test_second_waiter_has_own_deadline_without_cancelling_owned_dispatch(self):
        module = GatedTime()
        await self.new_center(modules=[module], config=CenterConfig(auto_pump=False, rules=()))
        request = CapabilityRequest("one", "clock.now", TimeArguments("UTC"))
        first = asyncio.create_task(self.center.gateway.invoke(module.descriptor.subsystem_id, request, WaitOptions(5000)))
        await turns()
        self.assertTrue(module.barrier.entered.is_set())
        second = asyncio.create_task(self.center.gateway.invoke(module.descriptor.subsystem_id, request, WaitOptions(100)))
        await turns()
        await advance(self.center, self.clock, .1)
        self.assertTrue(second.done())
        self.assertEqual(second.result().gateway_error, "wait_timeout")
        self.assertFalse(first.done())
        ref = second.result().request_ref
        self.assertFalse(self.center.gateway.tasks[ref].done())
        self.assertIn(ref, self.center.workspace.reservations)
        module.barrier.open()
        await reach(self.center, self.clock, first.done)
        self.assertIsInstance(first.result().subsystem_reply, Completed)
        self.assertEqual(module.executions, 1)
        self.assertEqual(len(self.center.workspace.inbox), 1)


if __name__ == "__main__":
    unittest.main()
