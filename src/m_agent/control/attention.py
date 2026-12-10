"""Mechanical business projections; receipt bookkeeping never creates work."""
from __future__ import annotations

from dataclasses import replace
from ..contracts.control import AttentionConfig, AttentionPatch, AttentionRule
from ..contracts.data import OperationSnapshot
from ..contracts.validation import encode, validate
from ..contracts.workspace import WorkspaceError
from .dataflow import stable_id


class AttentionPolicy:
    def __init__(self, center):
        self.center = center
        self.config = AttentionConfig()
        self.rules = {}
        self.expires = {}
        self.latest = {}
        self.delivered = {}
        self.terminal = set()

    def update(self, patch, expected_version):
        c = self.center
        validate(patch, AttentionPatch)
        if expected_version != self.config.version:
            raise WorkspaceError('version_conflict', 'Attention configuration changed')
        targets = [(r.subsystem_id, r.operation_ref) for r in patch.upsert] + list(patch.remove)
        if len(targets) != len(set(targets)):
            raise WorkspaceError('invalid_argument', 'Duplicate attention target')
        for sid, ref in targets:
            if sid not in c.descriptors or (ref and (ref.subsystem_id != sid or ref.instance_id != c.descriptors[sid].instance_id)):
                raise WorkspaceError('instance_mismatch')
        for rule in patch.upsert:
            if rule.min_interval_ms < 0 or rule.min_progress_delta_ms < 0:
                raise WorkspaceError('invalid_argument', 'Attention thresholds must be nonnegative')
        for target in patch.remove:
            self.rules.pop(target, None)
            self.expires.pop(target, None)
        for rule in patch.upsert:
            target = rule.subsystem_id, rule.operation_ref
            self.rules[target] = rule
            self.expires[target] = (c.clock.monotonic() + max(0, (rule.expires_at - c.clock.now()).total_seconds())
                                    if rule.expires_at else None)
        self.config = AttentionConfig(self.config.version + 1, tuple(self.rules.values()))
        self.reevaluate()
        c.emit('attention_updated', str(self.config.version))
        return self.config

    def observe(self, sid, snapshot):
        domain = snapshot.domain_state
        for operation in domain if isinstance(domain, tuple) else ():
            if isinstance(operation, OperationSnapshot) and operation.operation_ref not in self.terminal:
                self.latest[operation.operation_ref] = operation
        self.reevaluate()

    @staticmethod
    def projection(op):
        return (op.request.state, op.request.knowledge, op.request.uncertainty_reason,
                op.cancel_requested, op.progress.stage if op.progress else None,
                op.progress.confirmed_played_ms if op.progress else None,
                op.progress.total_audio_ms if op.progress else None)

    def reevaluate(self):
        c = self.center
        now = c.clock.monotonic()
        expired = [key for key, deadline in self.expires.items() if deadline is not None and deadline <= now + 1e-9]
        if expired:
            for key in expired:
                self.rules.pop(key, None)
                self.expires.pop(key, None)
            self.config = AttentionConfig(self.config.version + 1, tuple(self.rules.values()))
        for ref, op in tuple(self.latest.items()):
            if ref in self.terminal:
                continue
            projection = self.projection(op)
            old = self.delivered.get(ref)
            if old and old[0] == projection:
                continue
            rule = self.rules.get((ref.subsystem_id, ref), self.rules.get((ref.subsystem_id, None), AttentionRule(ref.subsystem_id)))
            important = old is None or old[0][:5] != projection[:5]
            if not important:
                if (now - old[1]) * 1000 + 1e-6 < rule.min_interval_ms:
                    continue
                before, current = old[0][5], projection[5]
                if before is not None and current is not None and abs(current - before) < rule.min_progress_delta_ms:
                    continue
            intent = c.workspace.requests.get(op.request.request_ref)
            chain_id = intent.chain_id if intent else stable_id('state-chain', ref)
            observation_id = stable_id('state', ref, projection, op.request.version)
            try:
                entry = c.workspace.receive_state(observation_id, op, c.clock.now(), eligible=True,
                                                  chain_id=chain_id)
            except WorkspaceError as exc:
                c.emit('state_backpressure', repr(ref), details=exc.code)
                continue
            self.delivered[ref] = projection, now
            c.emit('state_received', entry.entry_id, details=str(projection[5]))

    def finish(self, operation_ref):
        if operation_ref is None:
            return
        self.terminal.add(operation_ref)
        self.latest.pop(operation_ref, None)
        self.delivered.pop(operation_ref, None)
        # Already handed out frozen snapshots retain their content and assignment.
        for entry in tuple(self.center.workspace.inbox.values()):
            if (isinstance(entry.content, OperationSnapshot) and entry.content.operation_ref == operation_ref
                    and not entry.assigned_run and not entry.processed):
                self.center.workspace.set_eligibility(entry.entry_id, False, 'superseded_by_terminal')
