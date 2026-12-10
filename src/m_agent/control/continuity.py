"""Sampling publishes immutable observations before reliable receipt work."""
from __future__ import annotations

from dataclasses import replace
from time import perf_counter
from ..contracts.control import PSSFrame, PSSItem, SourceObservation
from ..contracts.data import SampleBatch, RetrievalValue
from ..contracts.validation import encode, validate


class ContinuityKernel:
    def __init__(self, center):
        self.center = center
        self.observations = {}
        self.last_success = {}
        self.next_due = {}
        self.rotation = 0
        self.frame_number = 0

    def report_item(self, report):
        c = self.center
        entry = c.entry_for(report.ref)
        kind = ('perception' if report.kind == 'input.received' else
                'memory' if isinstance(getattr(report.payload, 'value', None), RetrievalValue) else 'state')
        content = getattr(entry, 'projection', None) if entry else None
        return PSSItem(kind, report.subsystem_id, report.instance_id, report.report_id,
            content or report, report.occurred_at, report.ref,
            'received' if entry else 'observed_only', entry.acked if entry else False)

    async def collect(self, force=False):
        c = self.center
        now = c.clock.monotonic()
        reports = {}
        sources = []
        ids = tuple(c.descriptors)
        ordered = ids[self.rotation:] + ids[:self.rotation]
        self.rotation = (self.rotation + 1) % max(1, len(ids))
        for sid in ordered:
            desc = c.descriptors[sid]
            old = self.observations.get(sid)
            due = force or now + 1e-9 >= self.next_due.get(sid, 0)
            error, snapshot, mode, duration = None, old.snapshot if old else None, 'cached', 0.0
            if due:
                interval = dict(c.config.source_intervals).get(sid, c.config.sampling_interval_ms) / 1000
                self.next_due[sid] = now + interval  # skip missed slots; never accumulate frames
                started = perf_counter()
                try:
                    batch = c.registry.get(sid).sample(min(c.config.max_sample_reports,
                                                          c.effective_limits[sid].max_sample_reports))
                    validate(batch, SampleBatch)
                    if (batch.subsystem_id, batch.instance_id) != (sid, desc.instance_id):
                        raise ValueError('source identity mismatch')
                    if len(batch.reports) > min(c.config.max_sample_reports,
                                                c.effective_limits[sid].max_sample_reports):
                        raise ValueError('sample exceeds requested batch')
                    snapshot, mode = batch.snapshot, 'fresh'
                    self.last_success[sid] = now
                    for report in batch.reports:
                        reports[report.ref] = report
                    c.sampled_batches[sid] = batch
                except Exception as exc:
                    error = str(exc)[:256]
                    mode = 'cached' if snapshot else 'unavailable'
                    c.emit('source_error', sid, details=error)
                duration = (perf_counter() - started) * 1000
            last = self.last_success.get(sid)
            observation = SourceObservation(sid, desc.instance_id, mode,
                c.clock.now() if mode == 'fresh' else (old.last_success_at if old else None),
                snapshot, last is None or (now - last) * 1000 > c.config.source_stale_ms,
                error, duration)
            self.observations[sid] = observation
            sources.append(observation)
        for ref, report in c.result_cache.items():
            reports.setdefault(ref, report)
        items = [self.report_item(report) for report in reports.values()]
        for source in sources:
            if source.snapshot:
                items.append(PSSItem('state', source.subsystem_id, source.instance_id,
                    'snapshot', source.snapshot, source.snapshot.observed_at,
                    version=source.snapshot.version))
        self.frame_number += 1
        flows = tuple(c.workspace.flows.values())[-c.config.max_sample_reports:]
        frame = PSSFrame('pss-' + str(self.frame_number), c.clock.now(), now,
            tuple(sources), tuple(i for i in items if i.kind == 'perception'),
            tuple(i for i in items if i.kind == 'state'), tuple(i for i in items if i.kind == 'memory'), flows)
        # Payload cache is separate from reliable storage; retain identities when too large.
        if len(encode(frame)) > c.config.max_frame_bytes:
            frame = replace(frame, flow_observations=(), truncated=True)
            for field in ('memory_items', 'perception_items', 'state_items'):
                slim = tuple(replace(i, content=None) for i in getattr(frame, field))
                frame = replace(frame, **{field: slim})
                if len(encode(frame)) <= c.config.max_frame_bytes:
                    break
            if len(encode(frame)) > c.config.max_frame_bytes:
                frame = replace(frame, sources=tuple(replace(s, snapshot=None) for s in sources))
            while len(encode(frame)) > c.config.max_frame_bytes:
                for field in ('state_items', 'memory_items', 'perception_items', 'sources'):
                    values = getattr(frame, field)
                    if values:
                        frame = replace(frame, **{field: values[:-1]})
                        break
                else:
                    raise ValueError('Frame identity cannot fit configured capacity')
        c._frames.append(frame)
        c.monitor.observe(frame)
        c.emit('pss', frame.frame_id)
        # Receipt and attention happen after publication, never as a frame prerequisite.
        for report in reports.values():
            c.enqueue(report)
        for source in sources:
            if source.state == 'fresh' and source.snapshot:
                c.attention.observe(source.subsystem_id, source.snapshot)
        return frame
