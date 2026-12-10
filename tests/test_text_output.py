"""Real conversation output through public subsystem and controlled subject services."""
import asyncio
import unittest
from unittest.mock import patch

from m_agent.contracts.control import CenterConfig
from m_agent.contracts.data import (CapabilityRequest, Completed, InputSource, Ready, Rejected,
    StopOptions, UserTextInput)
from m_agent.contracts.interfaces import HostContext
from m_agent.contracts.subject import Command, Proposal, SubjectRunResult
from m_agent.contracts.workspace import ActionDraft, ActionRef, ActivityRecord, WorkspacePatch
from m_agent.control.center import ControlCenter
from m_agent.registry import SubsystemRegistry
from m_agent.subject import SubjectRunner
from m_agent.subsystems.execution.text_output import (MessageArguments, MessageError,
    MessageStore, TextOutputSubsystem, register_text_output_schemas)
from m_agent.subsystems.perception.user_text import UserTextSubsystem


class TextOutputTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.store = MessageStore(file_lookup=lambda value: value == 'known-file')
        self.store.accept_input('user-one', '你好', 'live-demo')
        self.subsystem = TextOutputSubsystem(self.store)
        self.assertIsInstance(await self.subsystem.start(HostContext()), Ready)

    async def asyncTearDown(self):
        await self.subsystem.stop(StopOptions(1000, 'cancel'))

    def request(self, request_id='send-one', text='你好，我可以帮你处理文件。', reply_to='user-one', file_ids=()):
        return CapabilityRequest(request_id, 'message.send', MessageArguments(text, reply_to, file_ids))

    async def test_actual_message_delivery_replay_and_distinct_client_ack(self):
        request = self.request(file_ids=('known-file',))
        reply = await self.subsystem.call(request)
        self.assertIsInstance(reply, Completed)
        self.assertEqual(reply.report.payload.outcome, 'succeeded')
        value = reply.report.payload.value
        self.assertEqual(self.store.get(value.message_id).text, request.arguments.text)
        self.assertEqual(self.store.get(value.message_id).delivery, 'stored')
        self.assertEqual(value.attachments, ('known-file',))
        self.assertFalse(reply.report.payload.effects['client_received'])
        self.assertEqual(reply.report.payload.effects['human_read'], 'unknown')
        self.store.acknowledge([value.message_id])
        first_ack = self.store.get(value.message_id).received_at
        self.store.acknowledge([value.message_id])
        self.assertEqual(self.store.get(value.message_id).received_at, first_ack)
        self.assertEqual(self.store.get(value.message_id).delivery, 'client_received')
        self.assertEqual(await self.subsystem.call(request), reply)
        self.assertEqual(len(self.store.messages), 2)
        self.assertFalse(reply.report.payload.effects['client_received'], 'original execution report is immutable')

    async def test_rejects_unknown_targets_files_and_conflicting_requests(self):
        self.assertIsInstance(await self.subsystem.call(self.request(reply_to='not-an-input')), Rejected)
        self.assertIsInstance(await self.subsystem.call(self.request(file_ids=('invented',))), Rejected)
        reply = await self.subsystem.call(self.request())
        self.assertIsInstance(await self.subsystem.call(self.request(text='changed')), Rejected)
        self.assertIsInstance(await self.subsystem.call(self.request('other', reply_to=reply.report.payload.value.message_id)), Rejected)
        self.assertEqual(len(self.store.messages), 2)

    async def test_capacity_failure_has_no_message_effect_and_input_ids_are_stable(self):
        self.store.max_messages = 1
        reply = await self.subsystem.call(self.request())
        self.assertEqual(reply.report.payload.outcome, 'failed')
        self.assertFalse(reply.report.payload.effects['message_stored'])
        self.assertEqual(len(self.store.messages), 1)
        self.store.accept_input('user-one', '你好', 'live-demo')
        with self.assertRaises(MessageError):
            self.store.accept_input('user-one', '不同文字', 'live-demo')
        with self.assertRaises(MessageError):
            self.store.accept_input('two', '容量不足', 'live-demo')
        self.assertEqual(len(self.store.messages), 1)

    async def test_ack_validation_is_atomic_and_user_input_not_human_read(self):
        reply = await self.subsystem.call(self.request())
        message_id = reply.report.payload.value.message_id
        with self.assertRaises(MessageError):
            self.store.acknowledge([message_id, 'unknown'])
        self.assertIsNone(self.store.get(message_id).received_at)
        with self.assertRaises(MessageError):
            self.store.acknowledge(['user-one'])

    async def test_subject_reply_without_affair_uses_prepared_reserved_action_and_reliable_result(self):
        registry = SubsystemRegistry()
        register_text_output_schemas(registry.schemas)
        source = UserTextSubsystem()
        store = MessageStore()
        output = TextOutputSubsystem(store, schemas=registry.schemas)
        registry.register_perception(source)
        registry.register_execution(output)
        decisions = []

        class DecisionAdapter:
            async def propose(inner, context, output_schema, budget):
                data = context.data
                feedback = data['feedback']
                decisions.extend(item for item in feedback if item['status'] == 'error')
                assigned = tuple(data['run']['assigned_entry_ids'])
                if feedback:
                    last = feedback[-1]
                    if last['method'] == 'prepare_action':
                        return Proposal((Command('invoke_action', (ActionRef(last['value']['action_id']),)),))
                    return Proposal(result=SubjectRunResult(processed_entry_ids=assigned))
                entries = [item['value'] for item in data['workspace']['items'] if item['kind'] == 'inbox'
                           and item['value']['entry_id'] in assigned]
                inputs = [v for v in entries if v['content']['kind'] == 'input.received']
                if not inputs:
                    return Proposal(result=SubjectRunResult(processed_entry_ids=assigned))
                entry_id = inputs[0]['entry_id']
                activity_id = context.run_id + '-reply'
                return Proposal((
                    Command('save_workspace', (WorkspacePatch(activities=(ActivityRecord(activity_id,
                        context.run_id, (), (entry_id,), '回答普通问候'),)),)),
                    Command('prepare_action', (ActionDraft(activity_id, 'reply', 'execution.text', 'message.send',
                        MessageArguments('你好，我在这里。', 'greeting'), (), (), '回复用户', (entry_id,)),))))

        center = ControlCenter(registry, {v.subsystem_id: HostContext() for v in registry.list_descriptors()},
            config=CenterConfig(auto_pump=False, rules=()), runner=SubjectRunner(DecisionAdapter()))
        observed = []
        call = output.call
        async def observe(request, wait):
            action = next(v for v in center.workspace.actions.values() if v.request_ref.request_id == request.request_id)
            observed.append((action, center.workspace.requests[action.request_ref], center.workspace.reservations[action.request_ref]))
            return await call(request, wait)
        self.assertEqual((await center.start()).phase, 'running')
        try:
            store.accept_input('greeting', '你好', 'live-demo')
            with patch.object(output, 'call', side_effect=observe):
                center.gateway.accept_text('perception.user_text', UserTextInput('greeting', '你好', InputSource('test', 'live-demo')))
                async def pump():
                    while not any(v.result_ref for v in center.workspace.requests.values() if v.capability == 'message.send'):
                        await center.tick()
                        await asyncio.sleep(0)
                await asyncio.wait_for(pump(), 5)
            self.assertEqual(decisions, [])
            self.assertEqual(len(observed), 1)
            action, intent, reservation = observed[0]
            self.assertEqual(action.draft.affair_ids, ())
            self.assertGreaterEqual(reservation.result_bytes, output.limits.max_report_bytes)
            self.assertEqual(intent.dispatch_count, 1)
            self.assertEqual(len(center.workspace.affairs), 0)
            self.assertEqual(len(store.messages), 2)
            result = next(v for v in center.workspace.inbox.values() if v.report and v.report.subsystem_id == 'execution.text')
            self.assertEqual(result.report.payload.value.message_id, store.messages[-1].message_id)
            self.assertIsNone(center.fault)
        finally:
            self.assertEqual((await center.stop(StopOptions(2000, 'cancel'))).phase, 'stopped')
