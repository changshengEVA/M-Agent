"""New public HTTP routes against actual runtime components, without external calls.

This config intentionally has no automatic memory rules or subject. Their full
integration is covered separately; this suite exercises upload/input identity,
data boundaries, and actual filesystem effects rather than substituting a fake app.
"""
import base64
from dataclasses import replace
from http.client import HTTPConnection
import json
from pathlib import Path
import tempfile
import threading
import unittest

from m_agent.real_config import Endpoint, RealConfig
from m_agent.real_runtime import RealRuntime
from m_agent.voice import VoiceConfig
from m_agent.web.server import DemoHTTPServer, RuntimeHost


class ChatHTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='m-agent-chat-http-')
        root = Path(self.temp.name)
        config = RealConfig(Endpoint('https://example.invalid/v1', 'test', 'not-a-key'),
                            Endpoint('https://example.invalid/v1', 'test', 'not-a-key'), 1024)
        def factory():
            runtime = RealRuntime(config, root / 'files', with_subject=False,
                                  voice_config=VoiceConfig.from_project(root))
            runtime.center.config = replace(runtime.center.config, rules=())
            return runtime
        self.host = RuntimeHost(factory).start()
        self.server = DemoHTTPServer(('127.0.0.1', 0), self.host)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
        self.thread.start()
        self.origin = f'http://127.0.0.1:{self.server.server_port}'

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)
        self.host.close()
        self.temp.cleanup()

    def request(self, method, path, body=None):
        connection = HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)
        try:
            connection.request(method, path, json.dumps(body).encode() if body is not None else None,
                               {'Origin': self.origin, 'Content-Type': 'application/json'})
            response = connection.getresponse()
            content = response.read()
            value = json.loads(content) if response.getheader('Content-Type', '').startswith('application/json') else content
            return response.status, value
        finally:
            connection.close()

    def upload(self, name='参与者.csv', content=b'id,name\n1,Ada\n', upload_id='upload-one'):
        return self.request('POST', '/api/files', {'name': name,
            'content_base64': base64.b64encode(content).decode(), 'upload_id': upload_id})

    def test_upload_replay_download_and_input_reference_identity(self):
        status, upload = self.upload()
        self.assertEqual(status, 201)
        self.assertEqual(self.upload(), (201, upload))
        status, data = self.request('GET', upload['download_url'])
        self.assertEqual((status, data), (200, b'id,name\n1,Ada\n'))
        body = {'text': '请读取附件', 'input_id': 'read-one', 'session_id': 'live-demo', 'file_ids': [upload['file_id']]}
        status, first = self.request('POST', '/api/input', body)
        self.assertEqual(status, 202)
        self.assertEqual(self.request('POST', '/api/input', body), (202, first))
        status, state = self.request('GET', '/api/state')
        self.assertEqual(status, 200)
        self.assertEqual(len(state['messages']), 1)
        message = state['messages'][0]
        self.assertEqual(message['message_id'], 'read-one')
        self.assertEqual(message['text'], '请读取附件')
        self.assertEqual(message['attachments'], [upload['file_id']])
        self.assertEqual(message['delivery'], 'accepted')
        self.assertEqual(len(state['files']), 1)
        self.assertEqual(state['apis']['llm'], [])
        self.assertEqual(state['apis']['embedding'], [])
        self.assertEqual(state['affairs'], [])
        self.assertTrue(state['runtime_instance_id'])

    def test_conflicts_unsupported_files_and_unknown_attachments_leave_no_partial_message(self):
        self.assertEqual(self.upload()[0], 201)
        self.assertIn(self.upload(content=b'changed')[0], (400, 409))
        self.assertEqual(self.upload(name='file.pdf', upload_id='pdf')[0], 400)
        self.assertEqual(self.upload(name='../escape.txt', upload_id='escape')[0], 400)
        self.assertEqual(self.upload(content=b'\xff', upload_id='bad-text')[0], 400)
        self.assertEqual(self.request('POST', '/api/input', {'text': 'read', 'file_ids': ['unknown']})[0], 400)
        self.assertEqual(self.request('POST', '/api/input', {'text': 'hello', 'input_id': 'same'})[0], 202)
        self.assertEqual(self.request('POST', '/api/input', {'text': 'changed', 'input_id': 'same'})[0], 409)
        _, state = self.request('GET', '/api/state')
        self.assertEqual(len(state['messages']), 1)
        self.assertEqual(len(state['files']), 1)

    def test_route_limits_and_voice_failures_do_not_simulate_success(self):
        self.assertEqual(self.upload(content=b'x' * 524289)[0], 413)
        self.assertEqual(self.request('POST', '/api/files', {'name': 'x.txt', 'content_base64': '!bad!'})[0], 400)
        self.assertEqual(self.request('POST', '/api/messages/ack', {'message_ids': ['missing']})[0], 400)
        self.assertEqual(self.request('POST', '/api/voice/synthesize', {'request_id': 'speak', 'message_id': 'missing'})[0], 400)
        self.assertEqual(self.request('POST', '/api/voice/transcribe', {'request_id': 'hear', 'mime_type': 'audio/wav',
            'audio_base64': base64.b64encode(b'not-wav').decode()})[0], 400)
        self.assertEqual(self.request('POST', '/api/voice/transcribe', {'request_id': 'hear', 'mime_type': 'audio/webm',
            'audio_base64': ''})[0], 400)
        _, state = self.request('GET', '/api/state')
        self.assertFalse(state['voice']['tts']['ready'])
        self.assertFalse(state['voice']['asr']['ready'])
        self.assertEqual(state['voice']['operations'], [])
        self.assertEqual(state['messages'], [])
