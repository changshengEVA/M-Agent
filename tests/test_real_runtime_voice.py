"""Real assembly voice gateway replay and failure visibility without network calls."""
import asyncio
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from m_agent.contracts.data import CapabilityRequest, Completed, StopOptions
from m_agent.real_config import Endpoint, RealConfig
from m_agent.real_runtime import RealRuntime
from m_agent.subsystems.execution.text_output import MessageArguments
from m_agent.voice import VoiceConfig


class RuntimeVoiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_terminal_voice_retry_queries_original_gateway_operation_and_preserves_failure(self):
        with tempfile.TemporaryDirectory(prefix='m-agent-voice-routes-') as directory:
            root = Path(directory)
            endpoint = Endpoint('https://example.invalid/v1', 'not-used', 'not-used')
            runtime = RealRuntime(RealConfig(endpoint, endpoint, 1024), root / 'files', with_subject=False,
                                  voice_config=VoiceConfig.from_project(root))
            runtime.center.config = replace(runtime.center.config, rules=())
            self.assertEqual((await runtime.center.start()).phase, 'running')
            try:
                runtime.input('你好', input_id='greeting')
                sent = await runtime.center.gateway.invoke('execution.text', CapabilityRequest('reply',
                    'message.send', MessageArguments('你好。', 'greeting')))
                self.assertIsInstance(sent.subsystem_reply, Completed)
                message_id = sent.subsystem_reply.report.payload.value.message_id
                operation = await runtime.synthesize('voice-one', message_id)
                async def wait_terminal():
                    nonlocal operation
                    while operation['status'] not in ('failed', 'succeeded', 'cancelled'):
                        await asyncio.sleep(0)
                        operation = runtime.voice_operation(operation['operation_id'])
                await asyncio.wait_for(wait_terminal(), 3)
                self.assertEqual(operation['status'], 'failed', 'uninstalled real dependency is an explicit failure')
                self.assertIn('unavailable', operation['error']['message'])
                self.assertFalse(operation['effects']['audio_produced'])
                retry = await runtime.synthesize('voice-one', message_id)
                self.assertEqual(retry['operation_id'], operation['operation_id'])
                self.assertEqual(retry['status'], 'failed')
                cancelled = runtime.voice_operation(operation['operation_id'], cancel=True)
                self.assertEqual(cancelled['cancellation']['subsystem_reply']['status'], 'already_finished')
                intents = [v for v in runtime.center.workspace.requests.values() if v.capability == 'voice.synthesize']
                self.assertEqual(len(intents), 1)
                self.assertEqual(intents[0].dispatch_count, 1)
                self.assertTrue(intents[0].result_ref)
                self.assertEqual(list(runtime.chat.events), [])
                self.assertEqual(list(runtime.embedding.events), [])
            finally:
                self.assertEqual((await runtime.center.stop(StopOptions(3000, 'cancel'))).phase, 'stopped')
