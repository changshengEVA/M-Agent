"""A single-process host with independent sampling and delivery responsibilities."""
from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from dataclasses import replace
from weakref import WeakKeyDictionary, ref as weakref

from ..clock import sleep, wait_for
from ..contracts.control import CenterConfig, CenterStartResult, CenterStopResult, TraceEvent
from ..contracts.data import (Accepted, Completed, Found, InputReceived, OperationRef, Pending,
    Ready, Rejected, ReportRef, RequestRef, ResultPayload, StopOptions, Stopped, SubsystemReport,
    CapabilityRequest, WaitOptions)
from ..contracts.interfaces import SystemClock
from ..contracts.validation import encode, validate
from ..contracts.workspace import WorkspaceError
from ..workspace.store import WorkspaceStore
from .attention import AttentionPolicy
from .continuity import ContinuityKernel
from .dataflow import activation, expand, flows_for, stable_id
from .gateway import CapabilityGateway
from .monitoring import MonitorRecorder


class ControlCenter:
    _owners = WeakKeyDictionary()
    terminal_flows = frozenset(('succeeded', 'failed', 'not_dispatched', 'abandoned'))

    def __init__(self, registry, contexts, workspace=None, config=None, runner=None, clock=None):
        self.registry = registry
        self.contexts = dict(contexts)
        self.clock = clock or SystemClock()
        self.config = config or CenterConfig()
        self.workspace = workspace if workspace is not None else WorkspaceStore(monotonic=self.clock.monotonic)
        self.workspace.bind_clock(self.clock.monotonic)
        self.runner = runner
        self.phase = 'created'
        self.descriptors = {}
        self.effective_limits = {}
        self.bindings = ()
        self.sampled_batches = {}
        self._frames = deque(maxlen=self.config.frame_cache_size)
        self.monitor = MonitorRecorder()
        self._trace = deque(maxlen=self.config.trace_capacity)
        self._sequence = 0
        self.result_cache = OrderedDict()
        self.ingress_queue = OrderedDict()
        self.ingress_due = {}
        self.ack_due = {}
        self.flow_tasks = {}
        self.kernel = ContinuityKernel(self)
        self.attention = AttentionPolicy(self)
        self.gateway = CapabilityGateway(self)
        from .scheduler import SubjectScheduler
        self.scheduler = SubjectScheduler(self)
        self._sample_lock = asyncio.Lock()
        self._tick_lock = asyncio.Lock()
        self._start_task = None
        self._start_jobs = {}
        self._stop_jobs = {}
        self._stop_task = None
        self._pump_task = None
        self._stop_mode = 'drain'
        self._start_result = None
        self._last_tick_sample = float('-inf')
        self.fault = None

    @property
    def frames(self):
        return tuple(self._frames)

    @property
    def trace(self):
        return tuple(self._trace)

    def emit(self, event, *refs, details=''):
        self._sequence += 1
        self._trace.append(TraceEvent(self._sequence, self.clock.monotonic(), event,
                                      tuple(str(r)[:512] for r in refs), str(details)[:512]))

    def _watch(self, task, label):
        def finished(completed):
            if completed.cancelled():
                return
            error = completed.exception()
            if error is not None:
                self.fault = f'{label}: {type(error).__name__}: {error}'[:512]
                self.emit('center_fault', label, details=self.fault)
                self._begin_stop('cancel')
        task.add_done_callback(finished)
        return task

    def entry_for(self, ref):
        return self.workspace.entry_for(ref)

    def _check_config(self):
        for name, value in vars(self.config).items():
            if name in ('rules', 'source_intervals', 'auto_pump'):
                continue
            if type(value) is not int or value <= 0:
                raise WorkspaceError('invalid_config', name)
        if self.config.max_frame_bytes < 2048:
            raise WorkspaceError('invalid_config', 'Frame budget must retain identities')
        self.descriptors = {d.subsystem_id: d for d in self.registry.list_descriptors()}
        if not self.descriptors or set(self.contexts) != set(self.descriptors):
            raise WorkspaceError('invalid_contexts', 'Provide exactly one context for each managed instance')
        for sid, interval in self.config.source_intervals:
            if sid not in self.descriptors or type(interval) is not int or interval <= 0:
                raise WorkspaceError('invalid_config', 'Invalid sampling interval')
        if len(dict(self.config.source_intervals)) != len(self.config.source_intervals) or type(self.config.auto_pump) is not bool:
            raise WorkspaceError('invalid_config', 'Duplicate source interval or invalid pump flag')
        self.bindings = expand(self.registry, tuple(self.descriptors.values()), self.config.rules)
        for sid in self.descriptors:
            instance = self.registry.get(sid)
            owner_ref = self._owners.get(instance)
            owner = owner_ref() if owner_ref else None
            if owner is not None and owner is not self:
                raise WorkspaceError('instance_owned', sid)
            sample = instance.sample(1)
            if isinstance(sample, Rejected) or sample.snapshot.lifecycle != 'registered':
                raise WorkspaceError('lifecycle_conflict', 'Only fresh, unstarted instances may be managed')
        for sid in self.descriptors:
            self._owners[self.registry.get(sid)] = weakref(self)

    async def start(self):
        if self.phase == 'stopped':
            return CenterStartResult(self.phase, error='lifecycle_conflict')
        if self._start_task is None:
            try:
                self._check_config()
            except (WorkspaceError, ValueError, TypeError) as exc:
                return CenterStartResult(self.phase, error=str(exc))
            self.phase = 'starting'
            self._start_task = asyncio.create_task(self._start())
        try:
            return await wait_for(self.clock, asyncio.shield(self._start_task), self.config.startup_timeout_ms / 1000)
        except asyncio.TimeoutError:
            self._begin_stop('cancel')
            return CenterStartResult(self.phase, error='startup_wait_timeout')
        except Exception as exc:
            self.fault = f'start: {type(exc).__name__}: {exc}'[:512]
            self._begin_stop('cancel')
            return CenterStartResult(self.phase, error=self.fault)

    async def _start(self):
        for sid in self.descriptors:
            self._start_jobs[sid] = asyncio.create_task(self.registry.get(sid).start(self.contexts[sid]))
        results = await asyncio.gather(*self._start_jobs.values(), return_exceptions=True)
        pairs = tuple(zip(self._start_jobs, results))
        error = None
        for sid, reply in pairs:
            if not isinstance(reply, Ready) or reply.instance_id != self.descriptors[sid].instance_id:
                error = 'source_start_failed:' + sid
            else:
                self.effective_limits[sid] = reply.effective_limits
        if not error:
            limits = self.workspace.limits
            for sid in self.descriptors:
                targets = [b for b in self.bindings if b.source_id == sid]
                count = 1 + len(targets)
                size = self.effective_limits[sid].max_report_bytes + sum(self.effective_limits[b.target_id].max_report_bytes for b in targets)
                if count > limits.max_inbox_records or size > limits.max_inbox_bytes:
                    error = 'insufficient_result_capacity:' + sid
                if len(targets) > limits.max_flow_records or count > limits.max_intent_records:
                    error = 'insufficient_flow_capacity:' + sid
            if not error:
                frame = await self.collect_once()
                if any(s.state != 'fresh' or s.snapshot.lifecycle != 'ready' for s in frame.sources):
                    error = 'initial_sample_failed'
        if error or self.phase == 'stopping':
            self._begin_stop('cancel')
            self._start_result = CenterStartResult(self.phase, pairs, error or 'stop_during_start')
        else:
            self.phase = 'running'
            self._start_result = CenterStartResult(self.phase, pairs)
            if self.config.auto_pump:
                self._pump_task = asyncio.create_task(self._pump())
        self.emit('center_started', self.phase, details=error or '')
        return self._start_result

    async def collect_once(self):
        async with self._sample_lock:
            if len(self.effective_limits) != len(self.descriptors):
                raise WorkspaceError('not_ready')
            frame = await self.kernel.collect(force=True)
            self._last_tick_sample = self.clock.monotonic()
            return frame

    def enqueue(self, report):
        entry = self.entry_for(report.ref)
        if entry:
            if not entry.acked:
                self.ack_due.setdefault(report.ref, self.clock.monotonic())
            return
        if report.ref in self.ingress_queue or len(self.ingress_queue) < self.config.ingress_queue_size:
            self.ingress_queue.setdefault(report.ref, report)

    def _cache_result(self, report):
        self.result_cache[report.ref] = report
        self.result_cache.move_to_end(report.ref)
        while (len(self.result_cache) > self.config.result_cache_size or
               sum(len(encode(item)) for item in self.result_cache.values()) > self.config.result_cache_bytes):
            self.result_cache.popitem(last=False)

    def receive(self, report):
        try:
            validate(report, SubsystemReport)
            desc = self.descriptors.get(report.subsystem_id)
            if desc is None or desc.instance_id != report.instance_id:
                raise WorkspaceError('instance_mismatch')
            if report.sequence < 1 or len(encode(report)) > self.effective_limits[report.subsystem_id].max_report_bytes:
                raise WorkspaceError('invalid_report')
            ref = RequestRef(report.subsystem_id, report.instance_id, report.request_id)
            intent = self.workspace.requests.get(ref)
            if report.kind == 'input.received':
                validate(report.payload, InputReceived)
                if desc.category != 'perception' or report.payload.input.input_id != report.request_id:
                    raise WorkspaceError('invalid_report')
                chain = intent.chain_id if intent else stable_id('input-chain', report.ref)
            else:
                validate(report.payload, ResultPayload)
                chain = intent.chain_id if intent else stable_id('report-chain', report.ref)
            if intent:
                cap = self.registry.resolve(ref.subsystem_id, intent.capability).capability
                if report.kind == 'input.received':
                    if cap.entrypoint != 'accept' or intent.arguments != report.payload.input:
                        raise WorkspaceError('request_mismatch')
                else:
                    if cap.entrypoint == 'accept':
                        raise WorkspaceError('request_mismatch')
                    if report.payload.outcome == 'succeeded':
                        self.registry.schemas.validate(cap.output_schema, report.payload.value)
                    if (cap.call_mode == 'background') != bool(report.operation_id):
                        raise WorkspaceError('operation_mismatch')
                    if intent.operation_ref and intent.operation_ref.operation_id != report.operation_id:
                        raise WorkspaceError('operation_mismatch')
            flows, intents = flows_for(report, self.bindings, chain)
            result_sizes = {f.request_ref: self.effective_limits[f.target_subsystem_id].max_report_bytes for f in flows}
            projection = None
            eligible = True
            if intent and intent.flow_id:
                flow = self.workspace.flows[intent.flow_id]
                source = self.entry_for(flow.source_ref).report
                projection = activation(report, flow, source)
                eligible = (report.payload.outcome != 'succeeded' or bool(projection and projection.items))
            already_received = self.entry_for(report.ref) is not None
            entry = self.workspace.receive_report(report, self.clock.now(), flows=flows,
                flow_result_bytes=result_sizes, flow_intents=intents, eligible=eligible,
                chain_id=chain, projection=projection)
            self.emit('duplicate_received' if already_received else 'received', entry.entry_id, repr(report.ref))
            self.ingress_queue.pop(report.ref, None)
            self.ingress_due.pop(report.ref, None)
            self._cache_result(report)
            if not entry.acked:
                self.ack_due.setdefault(report.ref, self.clock.monotonic())
            if report.operation_id:
                self.attention.finish(OperationRef(report.subsystem_id, report.instance_id, report.operation_id))
            self.gateway._assign(ref, entry)
            if not entry.acked:
                self._ack(report.ref)
            return entry
        except (WorkspaceError, ValueError, TypeError, KeyError) as exc:
            self.emit('receipt_rejected', repr(getattr(report, 'ref', 'invalid')), details=str(exc))
            if isinstance(report, SubsystemReport) and report.subsystem_id in self.descriptors:
                self.enqueue(report)
                self.ingress_due[report.ref] = self.clock.monotonic() + self.config.ack_retry_ms / 1000
            return None

    def _ack(self, ref):
        if self.clock.monotonic() + 1e-9 < self.ack_due.get(ref, float('inf')):
            return
        self.emit('ack_attempt', repr(ref))
        error = None
        success = False
        try:
            reply = self.registry.get(ref.subsystem_id).ack_reports((ref,))
            matches = tuple(item for item in getattr(reply, 'items', ()) if item.report_ref == ref)
            success = len(matches) == 1 and len(reply.items) == 1 and matches[0].status in ('acked', 'already_acked')
            if not success:
                error = 'invalid_ack_reply'
        except Exception as exc:
            error = str(exc)[:256]
        self.workspace.record_ack(ref, 'acked' if success else 'failed', error)
        if success:
            self.ack_due.pop(ref, None)
            self.emit('acked', repr(ref))
        else:
            self.ack_due[ref] = self.clock.monotonic() + self.config.ack_retry_ms / 1000

    async def tick(self):
        """One bounded round. Never await a downstream capability or subject run."""
        async with self._tick_lock:
            if self.phase not in ('running', 'stopping'):
                return
            now = self.clock.monotonic()
            if len(self.effective_limits) == len(self.descriptors) and now + 1e-9 >= self._last_tick_sample + self.config.sampling_interval_ms / 1000:
                async with self._sample_lock:
                    await self.kernel.collect()
                    self._last_tick_sample = now
            for ref, report in tuple(self.ingress_queue.items())[:self.config.max_ingress_per_tick]:
                if now + 1e-9 >= self.ingress_due.get(ref, 0):
                    self.receive(report)
            for ref in tuple(self.ack_due)[:self.config.max_ingress_per_tick]:
                self._ack(ref)
            queries = 0
            for ref, intent in tuple(self.workspace.requests.items()):
                if intent.status in ('prepared', 'rejected', 'not_dispatched', 'abandoned') or intent.result_ref:
                    continue
                if now + 1e-9 < self.gateway.query_due.get(ref, 0):
                    continue
                if queries >= self.config.max_queries_per_tick:
                    break
                queries += 1
                self.gateway.query_due[ref] = now + self.config.query_interval_ms / 1000
                reply = self.gateway.get_request(ref)
                if intent.status == 'acceptance_unknown' and isinstance(reply.subsystem_reply, Rejected):
                    task = self.gateway.tasks.get(ref)
                    if task is not None and not task.done():
                        continue
                    attempts = self.gateway.query_attempts.get(ref, 0) + 1
                    self.gateway.query_attempts[ref] = attempts
                    if attempts >= self.config.max_flow_attempts:
                        self.workspace.record_reply(ref, status='needs_intervention', error='acceptance_unverified')
                        self.gateway.query_due[ref] = float('inf')
                        if intent.flow_id:
                            self.workspace.update_flow(intent.flow_id, status='needs_intervention', error='acceptance_unverified')
                        try:
                            self.workspace.receive_state(stable_id('intervention', ref),
                                ('acceptance_unverified', ref), self.clock.now(), eligible=True, chain_id=intent.chain_id)
                        except WorkspaceError as exc:
                            self.emit('state_backpressure', repr(ref), details=exc.code)
            self._advance_flows()
            self.attention.reevaluate()
            self.scheduler.tick()
        await asyncio.sleep(0)

    def _advance_flows(self):
        active = sum(not task.done() for task in self.flow_tasks.values())
        occupied = set()
        now = self.clock.monotonic()
        for flow in tuple(self.workspace.flows.values()):
            if flow.status in self.terminal_flows:
                continue
            group = (flow.rule_id, flow.source_ref.subsystem_id, flow.source_ref.instance_id, flow.target_subsystem_id)
            if group in occupied:
                continue
            occupied.add(group)
            intent = self.workspace.requests[flow.request_ref]
            if intent.result_ref:
                continue  # receive_report already updates actual flow facts
            task = self.flow_tasks.get(flow.flow_id)
            if task and not task.done():
                continue
            if intent.status not in ('prepared', 'rejected'):
                continue
            if now + 1e-9 < flow.next_attempt_at or active >= self.config.max_flow_concurrency:
                continue
            if flow.attempts >= self.config.max_flow_attempts:
                self.workspace.update_flow(flow.flow_id, status='not_dispatched', error='retry_exhausted')
                self.workspace.record_reply(flow.request_ref, status='not_dispatched', release=True)
                self.emit('flow_not_dispatched', flow.flow_id)
                try:
                    self.workspace.receive_state(stable_id('flow-failure', flow.flow_id),
                        ('not_dispatched', flow.flow_id, flow.source_ref), self.clock.now(),
                        eligible=True, chain_id=intent.chain_id)
                except WorkspaceError as exc:
                    self.emit('state_backpressure', flow.flow_id, details=exc.code)
                continue
            self.workspace.update_flow(flow.flow_id, status='dispatching', attempts=flow.attempts + 1,
                                       next_attempt_at=now + self.config.flow_retry_ms / 1000)
            self.flow_tasks[flow.flow_id] = self._watch(asyncio.create_task(self._dispatch_flow(flow)), 'flow:' + flow.flow_id)
            active += 1

    async def _dispatch_flow(self, flow):
        cap = self.registry.resolve(flow.target_subsystem_id, flow.capability).capability
        request = CapabilityRequest(flow.request_ref.request_id, flow.capability, flow.arguments)
        reply = await self.gateway.invoke(flow.target_subsystem_id, request,
            WaitOptions(min(self.config.flow_wait_ms, cap.max_wait_ms)), _authorization='flow:' + flow.flow_id)
        current = self.workspace.flows[flow.flow_id]
        if current.status not in self.terminal_flows:
            self.workspace.update_flow(flow.flow_id, status='pending' if isinstance(reply.subsystem_reply, Rejected) else 'awaiting_result',
                                       error=reply.gateway_error)

    async def _pump(self):
        try:
            while self.phase == 'running':
                await self.tick()
                await sleep(self.clock, self.config.sampling_interval_ms / 1000)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.fault = f'{type(exc).__name__}: {exc}'[:512]
            self.emit('center_fault', details=self.fault)
            self._begin_stop('cancel')

    def _begin_stop(self, mode):
        self.phase = 'stopping'
        if mode == 'cancel':
            self._stop_mode = 'cancel'
            self.interrupt_subject('center_stopping')
        if self._stop_task is None or self._stop_task.done():
            self._stop_task = asyncio.create_task(self._stop())

    async def stop(self, options=None):
        options = options or StopOptions(wait_timeout_ms=self.config.stop_timeout_ms)
        validate(options, StopOptions)
        if options.wait_timeout_ms <= 0:
            raise ValueError('Stop wait must be positive')
        if self.phase == 'stopped':
            return self._stop_result()
        self._begin_stop(options.mode)
        try:
            await wait_for(self.clock, asyncio.shield(self._stop_task), options.wait_timeout_ms / 1000)
        except asyncio.TimeoutError:
            pass
        return self._stop_result()

    def _pending(self):
        pending = []
        for sid in self.descriptors:
            batch = self.sampled_batches.get(sid)
            if not batch or batch.snapshot.lifecycle != 'stopped' or batch.snapshot.pending_report_count:
                pending.append('source:' + sid)
        pending.extend('flow:' + f.flow_id for f in self.workspace.flows.values() if f.status not in self.terminal_flows)
        pending.extend('ack:' + repr(ref) for ref in self.ack_due)
        pending.extend('receipt:' + repr(ref) for ref in self.ingress_queue)
        pending.extend('dispatch:' + repr(ref) for ref, task in self.gateway.tasks.items() if not task.done())
        if self.scheduler.task and not self.scheduler.task.done():
            pending.append('subject:' + self.scheduler.current_run.run_id)
        pending.extend('request:' + repr(ref) for ref, intent in self.workspace.requests.items()
                       if intent.status in ('acceptance_unknown', 'needs_intervention'))
        return tuple(pending)

    def _stop_result(self):
        return CenterStopResult(self.phase, self._pending(),
            tuple(f.flow_id for f in self.workspace.flows.values() if f.status in ('failed', 'not_dispatched')))

    async def _stop(self):
        # Starts are owned even if their original waiter disappeared.
        while self._start_task and not self._start_task.done():
            for sid in self._start_jobs:
                if sid not in self._stop_jobs:
                    self._stop_jobs[sid] = asyncio.create_task(self.registry.get(sid).stop(StopOptions(wait_timeout_ms=100, mode='cancel')))
            await sleep(self.clock, .01)
        if not self.descriptors:
            self.phase = 'stopped'
            return
        while True:
            # Perception closes first. Unrelated execution may close in parallel.
            flows_pending = any(f.status not in self.terminal_flows for f in self.workspace.flows.values())
            source_pending = any((self.sampled_batches.get(sid) is None or
                                  self.sampled_batches[sid].snapshot.pending_report_count or
                                  self.sampled_batches[sid].snapshot.lifecycle != 'stopped')
                                 for sid, d in self.descriptors.items() if d.category == 'perception')
            input_pending = any(intent.capability in {c.name for c in self.descriptors[ref.subsystem_id].capabilities if c.entrypoint == 'accept'}
                                and not intent.result_ref and intent.status not in ('rejected', 'not_dispatched')
                                for ref, intent in self.workspace.requests.items())
            for sid, desc in self.descriptors.items():
                if desc.category == 'memory' and (flows_pending or source_pending or input_pending):
                    continue
                job = self._stop_jobs.get(sid)
                if job is None or (job.done() and not isinstance(job.result(), Stopped)):
                    self._stop_jobs[sid] = asyncio.create_task(self.registry.get(sid).stop(StopOptions(wait_timeout_ms=100, mode=self._stop_mode)))
            if len(self.effective_limits) == len(self.descriptors):
                await self.collect_once()
                await self.tick()
            else:
                # Failed initialization still has public lifecycle/ack responsibilities.
                for sid, job in self._stop_jobs.items():
                    if job.done() and isinstance(job.result(), Stopped):
                        self.sampled_batches[sid] = self.registry.get(sid).sample(1)
            jobs_done = all(job.done() for job in self._stop_jobs.values())
            if not self._pending() and jobs_done and all(t.done() for t in self.flow_tasks.values()):
                if self._pump_task and self._pump_task is not asyncio.current_task() and not self._pump_task.done():
                    self._pump_task.cancel()
                    await asyncio.gather(self._pump_task, return_exceptions=True)
                self.phase = 'stopped'
                self.emit('center_stopped')
                return
            await sleep(self.clock, min(.05, self.config.sampling_interval_ms / 1000))

    def get_latest_pss(self):
        return self._frames[-1] if self._frames else None

    def get_flow_deliveries(self, source_ref=None):
        return tuple(f for f in self.workspace.flows.values() if source_ref is None or f.source_ref == source_ref)

    def get_status(self):
        return {'phase': self.phase, 'fault': self.fault, 'frames': self.kernel.frame_number,
                'inbox': len(self.workspace.inbox), 'flows': len(self.workspace.flows),
                'pending_flows': sum(f.status not in self.terminal_flows for f in self.workspace.flows.values()),
                'ack_pending': len(self.ack_due), 'run_id': self.scheduler.current_run.run_id if self.scheduler.current_run else None,
                'runs': len(self.workspace.runs), 'pending': self._pending() if self.phase == 'stopping' else ()}

    def update_attention(self, patch, expected_version):
        return self.attention.update(patch, expected_version)

    def interrupt_subject(self, reason='interrupted'):
        return self.scheduler.interrupt(reason)
