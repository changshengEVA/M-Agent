"""Bounded standard-library HTTPS model clients. No automatic billable retries."""
import asyncio
from collections import deque
import json
import math
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler


class ModelAPIError(RuntimeError):
    pass


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ModelAPIError('API redirects are disabled')


class JSONClient:
    def __init__(self, endpoint, *, max_response_bytes=8 * 1024 * 1024, max_concurrency=4):
        if type(max_response_bytes) is not int or not 1 <= max_response_bytes <= 32 * 1024 * 1024:
            raise ValueError('Response byte limit must be in 1..33554432')
        if type(max_concurrency) is not int or not 1 <= max_concurrency <= 16:
            raise ValueError('Model concurrency must be in 1..16')
        self.endpoint = endpoint
        self.max_response_bytes = max_response_bytes
        self.events = deque(maxlen=512)
        self.calls = 0
        self.active = 0
        self.total_tokens = 0
        self._slots = asyncio.Semaphore(max_concurrency)
        self._workers = set()

    @staticmethod
    def _json_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('duplicate JSON key')
            result[key] = value
        return result

    @staticmethod
    def _invalid_constant(value):
        raise ValueError('non-finite JSON number')

    def _request(self, route, payload):
        try:
            data = None if payload is None else json.dumps(payload, ensure_ascii=False, allow_nan=False).encode('utf-8')
            request = Request(self.endpoint.base_url.rstrip('/') + '/' + route, data=data,
                headers={'Authorization': 'Bearer ' + self.endpoint.api_key, 'Content-Type': 'application/json'})
            with build_opener(_NoRedirect()).open(request, timeout=self.endpoint.timeout) as response:
                body = response.read(self.max_response_bytes + 1)
            if len(body) > self.max_response_bytes:
                raise ModelAPIError('API response exceeded byte limit')
            result = json.loads(body, object_pairs_hook=self._json_object, parse_constant=self._invalid_constant)
            if not isinstance(result, dict):
                raise ModelAPIError('API response must be a JSON object')
            return result
        except HTTPError as exc:
            # Do not include provider body: it can reflect private input or headers.
            exc.close()
            raise ModelAPIError(f'API HTTP {exc.code}') from None
        except (URLError, TimeoutError, OSError):
            raise ModelAPIError('API transport failed or timed out') from None
        except (ValueError, UnicodeError, RecursionError):
            raise ModelAPIError('API returned invalid JSON') from None
        except ModelAPIError:
            raise
        except Exception:
            raise ModelAPIError('API request failed') from None

    @staticmethod
    def _usage(result):
        usage = result.get('usage', {})
        if not isinstance(usage, dict):
            raise ModelAPIError('Invalid API usage envelope')
        output = {}
        for name in ('prompt_tokens', 'completion_tokens', 'total_tokens'):
            if name in usage:
                value = usage[name]
                if type(value) is not int or not 0 <= value <= 10 ** 12:
                    raise ModelAPIError('Invalid API token usage')
                output[name] = value
        return output

    async def _owned_request(self, route, payload, event):
        try:
            result = await asyncio.to_thread(self._request, route, payload)
            usage = self._usage(result)
            event.update(transport_status='succeeded', remote_outcome='response_received', usage=usage)
            if event['caller_status'] == 'waiting':
                event['status'] = 'succeeded'
            else:
                event['status'] = 'succeeded_after_' + event['caller_status']
            provider_id = result.get('id')
            if (isinstance(provider_id, str) and re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', provider_id)
                    and self.endpoint.api_key not in provider_id):
                event['provider_id'] = provider_id
            served_model = result.get('model')
            if (isinstance(served_model, str) and re.fullmatch(r'[A-Za-z0-9_./:-]{1,128}', served_model)
                    and self.endpoint.api_key not in served_model):
                event['served_model'] = served_model
            self.total_tokens += usage.get('total_tokens', 0)
            return result
        except Exception as exc:
            event.update(transport_status='failed', error=type(exc).__name__, remote_outcome='unknown')
            if event['caller_status'] == 'waiting':
                event['status'] = 'failed'
            raise
        finally:
            # The I/O worker owns this slot. Cancelling its caller cannot create
            # a fifth live network request while the original thread is running.
            self.active -= 1
            self._slots.release()
            event['elapsed_s'] = round(time.time() - event['started'], 3)

    def _worker_done(self, task):
        self._workers.discard(task)
        if not task.cancelled():
            task.exception()  # Retrieve failures even after the caller has gone.

    async def request(self, route, payload):
        if (not isinstance(route, str) or not re.fullmatch(r'[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*', route)
                or len(route) > 128):
            raise ValueError('A bounded relative API route is required')
        started = time.monotonic()
        try:
            await asyncio.wait_for(self._slots.acquire(), self.endpoint.timeout)
        except asyncio.TimeoutError:
            raise ModelAPIError('API concurrency wait timed out; no request sent') from None
        self.calls += 1
        event = {'call': self.calls, 'route': route, 'model': self.endpoint.model,
                 'started': time.time(), 'status': 'running', 'caller_status': 'waiting',
                 'transport_status': 'running', 'remote_outcome': 'unknown'}
        self.events.append(event)
        self.active += 1
        task = asyncio.create_task(self._owned_request(route, payload, event))
        self._workers.add(task)
        task.add_done_callback(self._worker_done)
        # A wall-clock wait bound does not claim that an HTTPS worker or the
        # remote inference stopped. Its socket timeout remains a transport bound.
        remaining = max(0, self.endpoint.timeout - (time.monotonic() - started))
        try:
            result = await asyncio.wait_for(asyncio.shield(task), remaining)
            event['caller_status'] = 'received'
            return result
        except asyncio.CancelledError:
            event.update(caller_status='caller_cancelled', status='caller_cancelled_remote_outcome_unknown')
            raise
        except asyncio.TimeoutError:
            event.update(caller_status='caller_timed_out', status='caller_timed_out_remote_outcome_unknown')
            raise ModelAPIError('API wait timed out; remote outcome unknown') from None


class ChatClient(JSONClient):
    async def chat(self, messages, *, json_mode=True):
        body = {'model': self.endpoint.model, 'messages': messages, 'max_tokens': 6144,
                'temperature': 0, 'stream': False}
        if urlsplit(self.endpoint.base_url).hostname == 'api.deepseek.com':
            body['thinking'] = {'type': 'disabled'}
        if json_mode:
            body['response_format'] = {'type': 'json_object'}
        data = await self.request('chat/completions', body)
        try:
            if not isinstance(data['choices'], list) or len(data['choices']) != 1:
                raise ModelAPIError('Invalid chat response envelope')
            choice = data['choices'][0]
            if choice['finish_reason'] != 'stop':
                raise ModelAPIError('Model output did not finish normally')
            content = choice['message']['content']
            if not isinstance(content, str) or not content.strip():
                raise ModelAPIError('Model returned empty content')
            return content
        except (KeyError, IndexError, TypeError):
            raise ModelAPIError('Invalid chat response envelope') from None


class EmbeddingClient(JSONClient):
    def __init__(self, endpoint, *, dimensions=1024):
        if type(dimensions) is not int or not 1 <= dimensions <= 4096:
            raise ValueError('Embedding dimensions must be in 1..4096')
        super().__init__(endpoint)
        self.dimensions = dimensions

    async def embed(self, texts):
        if (not isinstance(texts, list) or not 1 <= len(texts) <= 2048
                or any(not isinstance(s, str) or not s.strip() or len(s.encode('utf-8')) > 65536 for s in texts)):
            raise ValueError('Nonempty text batch required')
        output = []
        for start in range(0, len(texts), 10):
            batch = texts[start:start + 10]
            data = await self.request('embeddings', {'model': self.endpoint.model, 'input': batch,
                'dimensions': self.dimensions, 'encoding_format': 'float'})
            try:
                if not isinstance(data['data'], list) or len(data['data']) != len(batch):
                    raise ValueError('row count mismatch')
                if any(not isinstance(row, dict) or type(row.get('index')) is not int for row in data['data']):
                    raise ValueError('invalid row')
                rows = sorted(data['data'], key=lambda item: item['index'])
                if [row['index'] for row in rows] != list(range(len(batch))):
                    raise ValueError('index mismatch')
                for row in rows:
                    vector = row['embedding']
                    if (not isinstance(vector, list) or len(vector) != self.dimensions
                            or any(type(v) not in (int, float) or not math.isfinite(v) for v in vector)
                            or not 0 < math.hypot(*vector) < math.inf):
                        raise ValueError('invalid vector')
                    output.append(vector)
            except (ValueError, KeyError, TypeError, OverflowError):
                raise ModelAPIError('Invalid embedding response') from None
        return output
