"""Bounded observations of changed PSS data and successful affair commits.

This recorder is not a scheduler. Scores describe adjacent samples; they never
admit runs or change receipt, attention, or workspace behavior.
"""
from __future__ import annotations

from collections import OrderedDict, deque
from copy import deepcopy
from hashlib import sha256
import json

from ..contracts.control import PSSItem
from ..contracts.data import ReportRef
from ..contracts.validation import to_data


def public(value):
    value = to_data(value)
    if isinstance(value, dict):
        return {key: public(item) for key, item in value.items()
                if key not in ('lease', 'api_key', 'access_token', 'secret_key')}
    if isinstance(value, (list, tuple)):
        return [public(item) for item in value]
    return value


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'), allow_nan=False).encode('utf-8')


def _snapshot(value):
    if not isinstance(value, dict):
        return value
    # A snapshot's time/version describe the observation, not its domain data.
    return {key: item for key, item in value.items() if key not in ('observed_at', 'version')}


def _items(frame):
    """Identity-keyed objects make source rotation irrelevant to comparisons."""
    values = {}
    for source in frame.get('sources', ()):
        key = 'source:' + json.dumps([source.get('subsystem_id'), source.get('instance_id')])
        # The snapshot is already represented by its state item, once.
        semantic = {k: v for k, v in source.items()
                    if k not in ('last_success_at', 'sample_duration_ms', 'snapshot')}
        # Fresh vs cached says whether this collection polled the source; it
        # does not change the observed data. Staleness, errors and unavailable
        # sources still describe meaningful availability changes.
        if semantic.get('state') in ('fresh', 'cached'):
            semantic['state'] = 'available'
        values[key] = ('source', source, semantic)
    for category, field in (('perception', 'perception_items'), ('state', 'state_items'),
                            ('memory', 'memory_items')):
        for item in frame.get(field, ()):
            key = category + ':' + json.dumps([item.get('subsystem_id'),
                                               item.get('instance_id'), item.get('object_id')])
            semantic = {k: v for k, v in item.items() if k not in ('observed_at', 'version')}
            if item.get('object_id') == 'snapshot':
                semantic['content'] = _snapshot(item.get('content'))
            values[key] = (category, item, semantic)
    for flow in frame.get('flow_observations', ()):
        key = 'flow:' + str(flow.get('flow_id'))
        semantic = {k: v for k, v in flow.items() if k not in ('next_attempt_at', 'version')}
        values[key] = ('flow', flow, semantic)
    # Do not inflate every sample's denominator with an always-false flag.
    if frame.get('truncated'):
        values['frame:truncated'] = ('frame', True, True)
    return values


class MonitorRecorder:
    def __init__(self, max_frames=128, max_advances=256, max_bytes=16 * 1024 * 1024):
        if min(max_frames, max_advances, max_bytes) <= 0:
            raise ValueError('Monitor capacities must be positive')
        self.max_frames, self.max_advances, self.max_bytes = max_frames, max_advances, max_bytes
        self._records = OrderedDict()
        self._record_sizes = {}
        self._events = deque()
        self._advances = deque()
        self._advance_sizes = deque()
        self._previous = None
        self._previous_bytes = 0
        self._event_sequence = 0
        self._step_sequence = 0
        self.latest_frame_id = None
        self.sampled_count = 0
        self.unchanged_count = 0
        self.dropped_frames = 0
        self.dropped_advances = 0
        self.dropped_comparisons = 0

    def _put(self, record):
        identity = record['frame_id']
        self._records[identity] = record
        self._record_sizes[identity] = len(_encoded(record))

    def observe(self, frame):
        """Called at publication of every sample, independently of HTTP polling."""
        raw = public(frame)
        identity = raw['frame_id']
        if identity == self.latest_frame_id:
            return
        current = _items(raw)
        signatures = {key: (category, sha256(_encoded(value)).hexdigest())
                      for key, (category, _, value) in current.items()}
        previous_id = self.latest_frame_id
        old_record = self._records.get(previous_id)
        previous_values = _items(old_record['frame']) if old_record else {}
        baseline = self.sampled_count == 0
        comparison_unavailable = not baseline and self._previous is None
        previous = self._previous or {}
        keys = set(previous) | set(signatures)
        changed = [] if baseline or comparison_unavailable else [
            key for key in sorted(keys) if previous.get(key) != signatures.get(key)]
        diff = []
        for key in changed:
            kind = 'added' if key not in previous else 'removed' if key not in signatures else 'modified'
            entry = {'key': key, 'category': (signatures.get(key) or previous[key])[0],
                     'kind': kind, 'before': previous_values.get(key, (None, None))[1],
                     'after': current.get(key, (None, None))[1]}
            if key in previous and key not in previous_values:
                entry['before_unavailable'] = True
            diff.append(entry)
        self.sampled_count += 1
        self.latest_frame_id = identity
        self._previous = signatures
        self._previous_bytes = len(_encoded(signatures))
        event = baseline or bool(changed) or comparison_unavailable
        if event:
            self._event_sequence += 1
        else:
            self.unchanged_count += 1
        record = {'event_id': 'pss-event-' + str(self._event_sequence) if event else None,
                  'ordinal': self._event_sequence if event else None, 'frame_id': identity,
                  'previous_frame_id': previous_id, 'baseline': baseline,
                  'score': None if baseline or comparison_unavailable else
                           round(len(changed) * 100 / len(keys), 6) if keys else 0,
                  'changed_count': len(changed), 'total_count': len(keys),
                  'comparison_unavailable': comparison_unavailable, 'diff': diff, 'frame': raw}
        self._put(record)
        if event:
            self._events.append(identity)
        self._trim()

    def frame_metadata(self, frame_id):
        """Small read-time metadata survives a run without retaining another payload."""
        record = self._records.get(frame_id)
        if record is None:
            return {}
        return {key: value for key, value in record.items() if key not in ('frame', 'diff')}

    def _ensure_frame(self, frame, metadata):
        if frame.frame_id not in self._records:
            record = {'event_id': None, 'ordinal': None, 'frame_id': frame.frame_id,
                      'previous_frame_id': None, 'baseline': False, 'score': None,
                      'changed_count': None, 'total_count': None,
                      'comparison_unavailable': True, **metadata,
                      'diff': [], 'diff_retained': False, 'frame': public(frame)}
            self._put(record)

    @staticmethod
    def affected_affairs(patch):
        return tuple(dict.fromkeys(
            [write.affair_id for write in patch.affairs] +
            [identity for activity in patch.activities for identity in activity.affair_ids] +
            [identity for link in patch.evidence_links for identity in link.affair_ids]))

    @staticmethod
    def _entry_frames(entry_ids, inbox, held_frames):
        """First frame read in this run containing each recorded evidence item.

        This is information provenance, not a claim that a PSS frame caused a
        decision. Re-reading the same evidence in a later frame must not move
        its relationship away from the frame where this run first saw it.
        """
        found = []
        for identity in entry_ids:
            entry = inbox.get(identity)
            if entry is None:
                continue
            for frame in held_frames:
                items = frame.perception_items + frame.state_items + frame.memory_items
                if isinstance(entry.source_ref, ReportRef):
                    matches = any(item.report_ref == entry.source_ref for item in items)
                elif isinstance(entry.content, PSSItem):
                    matches = any(item == entry.content for item in items)
                else:
                    matches = False
                if matches:
                    found.append(frame.frame_id)
                    break
        return list(dict.fromkeys(found))

    def record_commit(self, *, run_id, patch, before, workspace, held_frames=(),
                      read_frame_id=None, trigger_entry_ids=(), frame_metadata=None,
                      commit_kind='save_workspace'):
        identities = self.affected_affairs(patch)
        if not identities:
            return  # A checkpoint without an affair is not an affair advancement.
        inbox, affairs = workspace.inbox, workspace.affairs
        trigger_frames = self._entry_frames(trigger_entry_ids, inbox, held_frames)
        changes = []
        for identity in identities:
            after = affairs.get(identity)
            if after is None:
                continue
            activities = [activity for activity in patch.activities if identity in activity.affair_ids]
            links = [link for link in patch.evidence_links if identity in link.affair_ids]
            evidence_ids = list(dict.fromkeys([e for activity in activities for e in activity.evidence_ids] +
                                             [link.entry_id for link in links]))
            basis_frames = self._entry_frames(evidence_ids, inbox, held_frames)
            affair_triggers = self._entry_frames([e for e in evidence_ids if e in trigger_entry_ids],
                                                inbox, held_frames)
            changes.append({'affair_id': identity, 'title': after.title,
                            'kind': 'created' if before.get(identity) is None else 'advanced',
                            'before': public(before.get(identity)), 'after': public(after),
                            'summary': '\n'.join(a.summary for a in activities if a.summary) or
                                       '\n'.join(link.interpretation for link in links if link.interpretation),
                            'activities': public(tuple(activities)), 'evidence_links': public(tuple(links)),
                            'frame_link_semantics': 'first_read_in_run_containing_evidence',
                            'evidence_ids': evidence_ids, 'basis_frame_ids': basis_frames,
                            'trigger_frame_ids': affair_triggers, 'frame_ids': basis_frames})
        if not changes:
            return
        self._step_sequence += 1
        basis_frames = list(dict.fromkeys(f for change in changes for f in change['basis_frame_ids']))
        record = {'advance_id': 'advance-' + str(self._step_sequence), 'step': self._step_sequence,
                  'run_id': run_id, 'commit_kind': commit_kind, 'read_frame_id': read_frame_id,
                  'frame_link_semantics': 'first_read_in_run_containing_evidence',
                  'trigger_entry_ids': list(trigger_entry_ids), 'trigger_frame_ids': trigger_frames,
                  'basis_frame_ids': basis_frames,
                  'frame_ids': list(dict.fromkeys(basis_frames + trigger_frames)), 'affairs': changes}
        required = set(record['frame_ids']) | ({read_frame_id} if read_frame_id else set())
        for frame in held_frames:
            if frame.frame_id in required:
                self._ensure_frame(frame, (frame_metadata or {}).get(frame.frame_id, {}))
        # Missing sources are explicit, never a link to whichever frame is newest.
        record['unavailable_frame_ids'] = sorted(required - self._records.keys())
        self._advances.append(record)
        self._advance_sizes.append(len(_encoded(record)))
        self._trim()

    def _references(self):
        refs = set(self._events)
        if self.latest_frame_id:
            refs.add(self.latest_frame_id)
        for advance in self._advances:
            refs.update(advance['frame_ids'])
            if advance['read_frame_id']:
                refs.add(advance['read_frame_id'])
        return refs

    def _sweep(self):
        needed = self._references()
        for identity in tuple(self._records):
            if identity not in needed:
                self._records.pop(identity)
                self._record_sizes.pop(identity)

    def _drop_event(self):
        self._events.popleft()
        self.dropped_frames += 1

    def _drop_advance(self):
        self._advances.popleft()
        self._advance_sizes.popleft()
        self.dropped_advances += 1

    @property
    def retained_bytes(self):
        return sum(self._record_sizes.values()) + sum(self._advance_sizes) + self._previous_bytes

    def _trim(self):
        while len(self._events) > self.max_frames:
            self._drop_event()
        while len(self._advances) > self.max_advances:
            self._drop_advance()
        self._sweep()
        while self.retained_bytes > self.max_bytes:
            if self._events:
                self._drop_event()
            elif self._advances:
                self._drop_advance()
            elif self._records:
                # An individually oversized frame cannot consume unbounded history.
                self._records.clear()
                self._record_sizes.clear()
            else:
                self._previous = None
                self._previous_bytes = 0
                self.dropped_comparisons += 1
            self._sweep()

    def snapshot(self):
        event_ids = set(self._events)
        referenced = {f for a in self._advances for f in a['frame_ids']}
        referenced.update(a['read_frame_id'] for a in self._advances if a['read_frame_id'])
        return deepcopy({'schema_version': 2,
            'frames': [self._records[identity] for identity in self._events],
            'frame_refs': {identity: record for identity, record in self._records.items()
                           if identity in referenced and identity not in event_ids},
            'advances': list(self._advances),
            'latest_frame_id': self.latest_frame_id, 'sampled_count': self.sampled_count,
            'unchanged_count': self.unchanged_count, 'advance_count': self._step_sequence,
            'threshold': {'metric': 'changed_item_ratio', 'default': 10,
                          'comparison': 'strictly_greater', 'affects_scheduling': False},
            'retention': {'max_frames': self.max_frames, 'max_advances': self.max_advances,
                          'max_bytes': self.max_bytes, 'retained_bytes': self.retained_bytes,
                          'retained_frames': len(self._events), 'retained_advances': len(self._advances),
                          'retained_frame_payloads': len(self._records),
                          'dropped_frames': self.dropped_frames, 'dropped_advances': self.dropped_advances,
                          'dropped_comparisons': self.dropped_comparisons}})
