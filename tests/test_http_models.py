"""The HTTP transport is the only replaced boundary; no real keys or API calls."""
import asyncio
from collections import deque
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from m_agent.adapters.http_models import (ChatClient, EmbeddingClient, JSONClient,
                                         ModelAPIError, _NoRedirect)
from m_agent.real_config import Endpoint, RealConfig, read_env


SECRET = 'test-secret-never-logged'


def endpoint(**kwargs):
    return Endpoint(kwargs.get('base_url', 'https://api.example.com/v1'), 'unit-model', SECRET,
                    kwargs.get('timeout', 2))


class Response:
    def __init__(self, body):
        self.body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.closed = False
        self.requested_bytes = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.closed = True

    def read(self, count):
        self.requested_bytes = count
        return self.body[:count]


class HTTPBoundary:
    def __init__(self, *responses):
        self.responses = deque(responses)
        self.requests = []
        self.handlers = []
        self.entered = threading.Event()
        self.release = threading.Event()
        self.gate_first = False

    def build(self, *handlers):
        self.handlers.extend(handlers)
        return self

    def open(self, request, *, timeout):
        self.requests.append((request, timeout))
        index = len(self.requests)
        self.entered.set()
        if self.gate_first and index == 1 and not self.release.wait(3):
            raise TimeoutError('Test barrier was not released')
        response = self.responses.popleft()
        if isinstance(response, Exception):
            raise response
        return response


class HTTPModelTests(unittest.IsolatedAsyncioTestCase):
    def boundary(self, *responses):
        boundary = HTTPBoundary(*responses)
        mocked = patch('m_agent.adapters.http_models.build_opener', boundary.build)
        mocked.start()
        self.addCleanup(mocked.stop)
        self.addCleanup(boundary.release.set)
        return boundary

    async def test_real_request_shape_and_only_bounded_safe_usage_enters_diagnostics(self):
        response = Response({'id': 'provider-17', 'model': 'served-model-version', 'choices': [{'finish_reason': 'stop',
                            'message': {'content': '{"answer":"ready"}'}}],
                             'usage': {'total_tokens': 9, 'prompt_tokens': 6,
                                       'private_detail': SECRET}})
        boundary = self.boundary(response)
        client = ChatClient(endpoint(base_url='https://api.deepseek.com/v1'))
        result = await client.chat([{'role': 'user', 'content': 'json please'}])
        self.assertEqual(result, '{"answer":"ready"}')
        request, timeout = boundary.requests[0]
        self.assertEqual(request.full_url, 'https://api.deepseek.com/v1/chat/completions')
        self.assertEqual(request.get_header('Authorization'), 'Bearer ' + SECRET)
        body = json.loads(request.data)
        self.assertEqual(body['response_format'], {'type': 'json_object'})
        self.assertEqual(body['thinking'], {'type': 'disabled'})
        self.assertTrue(any(isinstance(handler, _NoRedirect) for handler in boundary.handlers))
        self.assertEqual(timeout, 2)
        self.assertEqual(client.total_tokens, 9)
        self.assertEqual(client.active, 0)
        self.assertEqual(client.events[0]['usage'], {'total_tokens': 9, 'prompt_tokens': 6})
        self.assertEqual(client.events[0]['served_model'], 'served-model-version')
        self.assertNotIn(SECRET, json.dumps(list(client.events)))
        self.assertTrue(response.closed)

    async def test_cancelled_caller_retains_worker_slot_until_http_finishes(self):
        boundary = self.boundary(Response({'ok': True}), Response({'ok': True}))
        boundary.gate_first = True
        client = JSONClient(endpoint(), max_concurrency=1)
        first = asyncio.create_task(client.request('models', None))
        self.assertTrue(await asyncio.to_thread(boundary.entered.wait, 1))
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        self.assertEqual(client.active, 1)
        self.assertEqual(client.events[0]['status'], 'caller_cancelled_remote_outcome_unknown')
        second = asyncio.create_task(client.request('models', None))
        await asyncio.sleep(0)  # Scheduling barrier, not a timing assumption.
        self.assertEqual(len(boundary.requests), 1)
        self.assertEqual(client.calls, 1)
        boundary.release.set()
        self.assertEqual(await second, {'ok': True})
        self.assertEqual(client.active, 0)
        self.assertEqual(client.events[0]['status'], 'succeeded_after_caller_cancelled')
        self.assertEqual(client.events[0]['remote_outcome'], 'response_received')
        self.assertEqual(len(boundary.requests), 2)

    async def test_wall_wait_timeout_does_not_claim_worker_or_remote_stopped(self):
        boundary = self.boundary(Response({'ok': True}))
        boundary.gate_first = True
        client = JSONClient(endpoint(timeout=0.05), max_concurrency=1)
        request = asyncio.create_task(client.request('models', None))
        self.assertTrue(await asyncio.to_thread(boundary.entered.wait, 1))
        with self.assertRaisesRegex(ModelAPIError, 'remote outcome unknown'):
            await request
        self.assertEqual(client.active, 1)
        self.assertEqual(client.events[0]['status'], 'caller_timed_out_remote_outcome_unknown')
        with self.assertRaisesRegex(ModelAPIError, 'no request sent'):
            await client.request('models', None)
        self.assertEqual(len(boundary.requests), 1)
        boundary.release.set()
        await asyncio.gather(*tuple(client._workers))
        self.assertEqual(client.active, 0)
        self.assertEqual(client.events[0]['status'], 'succeeded_after_caller_timed_out')

    async def test_cancelled_caller_late_transport_failure_is_consumed(self):
        boundary = self.boundary(URLError(SECRET))
        boundary.gate_first = True
        client = JSONClient(endpoint(), max_concurrency=1)
        first = asyncio.create_task(client.request('models', None))
        self.assertTrue(await asyncio.to_thread(boundary.entered.wait, 1))
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        owned = tuple(client._workers)
        boundary.release.set()
        await asyncio.gather(*owned, return_exceptions=True)
        self.assertEqual(client.active, 0)
        self.assertEqual(client.events[0]['transport_status'], 'failed')
        self.assertNotIn(SECRET, json.dumps(list(client.events)))

    async def test_sensitive_http_and_transport_errors_are_not_exposed_or_retried(self):
        errors = [HTTPError('https://api.example.com', 401, SECRET, {}, io.BytesIO(SECRET.encode())),
                  URLError(SECRET), OSError(SECRET), TypeError(SECRET)]
        boundary = self.boundary(*errors)
        client = JSONClient(endpoint())
        for _ in errors:
            with self.assertRaises(ModelAPIError) as caught:
                await client.request('models', None)
            self.assertNotIn(SECRET, str(caught.exception))
        self.assertEqual(len(boundary.requests), 4)
        self.assertEqual(client.active, 0)
        self.assertNotIn(SECRET, json.dumps(list(client.events)))

    async def test_redirect_does_not_create_authorized_request_to_another_host(self):
        boundary = self.boundary(Response({'ok': True}))
        client = JSONClient(endpoint())
        await client.request('models', None)
        original, _ = boundary.requests[0]
        redirect = next(handler for handler in boundary.handlers if isinstance(handler, _NoRedirect))
        with self.assertRaisesRegex(ModelAPIError, 'redirects are disabled') as caught:
            redirect.redirect_request(original, None, 302, SECRET, {}, 'https://another.example/' + SECRET)
        self.assertNotIn(SECRET, str(caught.exception))
        self.assertEqual(len(boundary.requests), 1)

    async def test_json_must_be_bounded_object_without_duplicate_keys_or_nonfinite_numbers(self):
        bodies = [b'[]', b'{"n":NaN}', b'{"n":1,"n":2}', b'bad json', b'{"x":"' + b'x' * 100 + b'"}']
        boundary = self.boundary(*(Response(body) for body in bodies))
        client = JSONClient(endpoint(), max_response_bytes=64)
        for body in bodies:
            with self.subTest(body=body):
                with self.assertRaises(ModelAPIError):
                    await client.request('models', None)
        self.assertEqual(len(boundary.requests), len(bodies))

    async def test_invalid_usage_and_chat_envelopes_fail_with_sanitized_error(self):
        replies = [{'usage': {'total_tokens': True}}, {'usage': {'total_tokens': -1}}, {'usage': SECRET},
                   {'choices': []}, {'choices': [{'finish_reason': SECRET, 'message': {'content': SECRET}}]},
                   {'choices': [{'finish_reason': 'stop', 'message': {'content': []}}]},
                   {'choices': [{'finish_reason': 'stop', 'message': {'content': ' '}}]}]
        self.boundary(*(Response(body) for body in replies))
        client = ChatClient(endpoint())
        for body in replies:
            with self.subTest(body=body):
                with self.assertRaises(ModelAPIError) as caught:
                    await client.chat([{'role': 'user', 'content': 'hello'}])
                self.assertNotIn(SECRET, str(caught.exception))
        self.assertNotIn(SECRET, json.dumps(list(client.events)))

    async def test_embedding_batch_order_and_shape(self):
        rows = [{'index': index, 'embedding': [float(index + 1), 1.0]} for index in reversed(range(10))]
        boundary = self.boundary(Response({'data': rows}), Response({'data': [{'index': 0, 'embedding': [11.0, 1.0]}]}))
        client = EmbeddingClient(endpoint(), dimensions=2)
        output = await client.embed([str(i) for i in range(11)])
        self.assertEqual(output, [[float(i + 1), 1.0] for i in range(11)])
        self.assertEqual([len(json.loads(request.data)['input']) for request, _ in boundary.requests], [10, 1])

    async def test_invalid_embedding_rows_vectors_and_inputs(self):
        rows = [[], [{'index': True, 'embedding': [1, 0]}], [{'index': 1, 'embedding': [1, 0]}],
                [{'index': 0, 'embedding': [True, 0]}], [{'index': 0, 'embedding': [0, 0]}],
                [{'index': 0, 'embedding': [1]}], [{'index': 0, 'embedding': '12'}],
                [{'index': 0, 'embedding': [10 ** 1000, 0]}]]
        boundary = self.boundary(*(Response({'data': row}) for row in rows))
        client = EmbeddingClient(endpoint(), dimensions=2)
        for row in rows:
            with self.subTest(row=row):
                with self.assertRaises(ModelAPIError):
                    await client.embed(['text'])
        for value in ('text', [], [' '], [None], ['x'] * 2049):
            with self.subTest(value_type=type(value).__name__):
                with self.assertRaises(ValueError):
                    await client.embed(value)
        self.assertEqual(len(boundary.requests), len(rows))


class RealConfigurationTests(unittest.TestCase):
    def test_configuration_is_literal_and_never_executes_shell_text(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / '.env'
            path.write_text('# comment\nexport NAME="$(Get-Content private)"\nOTHER=abc=123\n'
                            'QUOTED=\'`whoami`\'\nINVALID KEY=ignored\n', encoding='utf-8')
            self.assertEqual(read_env(path), {'NAME': '$(Get-Content private)', 'OTHER': 'abc=123', 'QUOTED': '`whoami`'})

    def test_endpoint_and_dimensions_enforce_limits_without_exposing_keys(self):
        for timeout in (True, 0, -1, float('nan'), float('inf'), 601, '1'):
            with self.subTest(timeout=timeout):
                with self.assertRaises(ValueError):
                    endpoint(timeout=timeout)
        for url in ('http://api.example.com', 'https://user:secret@api.example.com',
                    'https://api.example.com?token=secret', 'https://api.example.com#secret',
                    'https://api.example.com:70000', 'https://api.example.com\n', 'https://[bad'):
            with self.subTest(url=url):
                with self.assertRaises(ValueError) as caught:
                    endpoint(base_url=url)
                self.assertNotIn('secret', str(caught.exception))
        for dimensions in (True, 0, 4097, 1.5):
            with self.subTest(dimensions=dimensions):
                with self.assertRaises(ValueError):
                    RealConfig(endpoint(), endpoint(), dimensions)
                with self.assertRaises(ValueError):
                    EmbeddingClient(endpoint(), dimensions=dimensions)
        self.assertNotIn(SECRET, repr(endpoint()))
        self.assertNotIn(SECRET, json.dumps(RealConfig(endpoint(), endpoint()).public()))

    def test_environment_overrides_file_without_expanding_value_expressions(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / '.env'
            path.write_text('\n'.join(f'{prefix}_{name}={value}'
                            for prefix in ('M_AGENT_LLM', 'M_AGENT_EMBED')
                            for name, value in (('BASE_URL', 'https://api.example.com/v1'),
                                                ('MODEL', 'file-model'), ('API_KEY', SECRET))), encoding='utf-8')
            with patch.dict('os.environ', {'M_AGENT_LLM_MODEL': 'environment-model'}, clear=True):
                config = RealConfig.load(path)
            self.assertEqual(config.llm.model, 'environment-model')
            self.assertEqual(config.embedding.model, 'file-model')
            self.assertEqual(config.embedding_dimensions, 1024)

    def test_bad_numeric_configuration_does_not_echo_its_value(self):
        for name in ('M_AGENT_LLM_TIMEOUT', 'M_AGENT_EMBED_DIMENSIONS'):
            with patch.dict('os.environ', {name: SECRET}, clear=True):
                with self.assertRaises(ValueError) as caught:
                    RealConfig.load('does-not-exist.env')
                self.assertNotIn(SECRET, str(caught.exception))


if __name__ == '__main__':
    unittest.main()
