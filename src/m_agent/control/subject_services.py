"""Lease-bound services. No registry, subsystem or mutable store is model-visible."""
from __future__ import annotations

from dataclasses import fields, is_dataclass, replace
from ..contracts.control import GatewayReply, PSSItem
from ..contracts.data import CapabilityRequest, Completed, Found, ReportRef, RequestRef, WaitOptions
from ..contracts.workspace import (ActionRef, RequestIntent, WorkspaceError, WorkspaceQuery, ViewLimits)
from .dataflow import stable_id


class SubjectServices:
    def __init__(self, center, run):
        self._center = center
        self.run_id = run.run_id
        self.lease = run.lease
        initial_pss = center.get_latest_pss()
        self._held_frames = [] if initial_pss is None else [initial_pss]
        self._read_frame_id = initial_pss.frame_id if initial_pss else None
        self._frame_metadata = {frame.frame_id: center.monitor.frame_metadata(frame.frame_id)
                                for frame in self._held_frames}
        self._trigger_entry_ids = tuple(run.trigger.entry_ids)

    def _check(self, kind=None):
        store = self._center.workspace
        return store.consume_budget(self.run_id, self.lease, kind) if kind else store.check_lease(self.run_id, self.lease)

    def read_workspace(self, query=None, cursor=None, limits=None):
        self._check()  # Store accounts the read once, including fixed-view pages.
        return self._visible(self._center.workspace.read_workspace(self.run_id, self.lease, query, cursor, limits))

    def read_pss(self):
        self._check('reads')
        frame = self._center.get_latest_pss()
        self._read_frame_id = frame.frame_id if frame else None
        if frame is not None and not any(old.frame_id == frame.frame_id for old in self._held_frames):
            # At most one initial frame plus max_reads frames can be retained by
            # a live run; the scheduler owns the lifetime of these references.
            self._held_frames.append(frame)
            self._frame_metadata[frame.frame_id] = self._center.monitor.frame_metadata(frame.frame_id)
        return frame

    def save_workspace(self, patch):
        self._check()
        before = self.monitor_before(patch)
        result = self._center.workspace.save_workspace(self.run_id, self.lease, patch)
        self.monitor_commit(patch, before)
        self._center.emit('checkpoint', self.run_id)
        return result

    def monitor_before(self, patch):
        # The workspace remains the authority for validating the proposed patch.
        # Do not inspect an invalid patch before it gets its normal validation error.
        return dict(self._center.workspace.affairs)

    def monitor_commit(self, patch, before, commit_kind='save_workspace'):
        self._center.monitor.record_commit(run_id=self.run_id, patch=patch, before=before,
            workspace=self._center.workspace, held_frames=self._held_frames,
            read_frame_id=self._read_frame_id, trigger_entry_ids=self._trigger_entry_ids,
            frame_metadata=self._frame_metadata, commit_kind=commit_kind)

    def adopt_observation(self, ref):
        self._check('writes')
        c = self._center
        if isinstance(ref, PSSItem) and ref.report_ref is not None:
            ref = ref.report_ref
        if isinstance(ref, ReportRef):
            entry = c.entry_for(ref)
            if entry:
                return entry.entry_id
            report = c.ingress_queue.get(ref) or c.result_cache.get(ref)
            if report is None:
                for frame in tuple(self._held_frames) + c.frames:
                    for item in frame.perception_items + frame.state_items + frame.memory_items:
                        if item.report_ref == ref and hasattr(item.content, 'report_id'):
                            report = item.content
            if report is None:
                raise WorkspaceError('observation_expired')
            entry = c.receive(report)
            if not entry:
                raise WorkspaceError('delivery_pending')
            return entry.entry_id
        if isinstance(ref, PSSItem):
            found = any(ref in frame.state_items for frame in tuple(self._held_frames) + c.frames)
            if not found:
                raise WorkspaceError('observation_expired')
            if ref.content is None:
                raise WorkspaceError('observation_body_omitted')
            identity = stable_id('adopt', ref.subsystem_id, ref.instance_id, ref.object_id, ref.version, 'projection-v0')
            old = next((entry for entry in c.workspace.inbox.values() if entry.source_ref == identity), None)
            if old is not None:
                return old.entry_id  # Retain the original immutable observation time.
            entry = c.workspace.receive_state(identity, ref, c.clock.now(), eligible=False,
                                               chain_id=self._check().trigger.chain_id)
            return entry.entry_id
        raise WorkspaceError('invalid_reference')

    def prepare_action(self, draft):
        run = self._check('writes')
        c = self._center
        if c.phase != 'running':
            raise WorkspaceError('stopping')
        request = CapabilityRequest(stable_id('action-request', draft.activity_id, draft.action_key),
                                    draft.capability, draft.arguments)
        c.gateway.validate_request(draft.target_subsystem_id, request)
        ref = RequestRef(draft.target_subsystem_id, c.descriptors[draft.target_subsystem_id].instance_id,
                         request.request_id)
        intent = RequestIntent(ref, draft.capability, draft.arguments, self.run_id,
                               chain_id=run.trigger.chain_id)
        action = c.workspace.prepare_action(self.run_id, self.lease, draft, intent,
                                            c.effective_limits[draft.target_subsystem_id].max_report_bytes)
        c.emit('action_prepared', action.action_id, repr(ref), self.run_id)
        return action.ref

    async def invoke_action(self, action_ref, wait=None):
        self._check('calls')
        c = self._center
        action = c.workspace.get_action(action_ref)
        if action.status == 'abandoned':
            raise WorkspaceError('action_abandoned')
        intent = c.workspace.requests[action.request_ref]
        request = CapabilityRequest(action.request_ref.request_id, intent.capability,
                                    intent.arguments, intent.context_ref)
        reply = await c.gateway.invoke(action.request_ref.subsystem_id, request, wait or WaitOptions(),
                                       _authorization=(self.run_id, self.lease))
        return self._visible(reply)

    def _visible(self, value):
        """Keep unreceived result payloads behind every subject read boundary.

        Audit storage retains the actual command reply. Reading that audit must
        not expose more result authority than invoking/querying the command did.
        """
        if isinstance(value, GatewayReply) and value.delivery_state == 'delivery_pending':
            return GatewayReply(request_ref=value.request_ref, delivery_state='delivery_pending', gateway_error=value.gateway_error)
        if is_dataclass(value) and not isinstance(value, type):
            return replace(value, **{field.name: self._visible(getattr(value, field.name)) for field in fields(value)})
        if isinstance(value, tuple):
            return tuple(self._visible(item) for item in value)
        if isinstance(value, dict):
            return {key: self._visible(item) for key, item in value.items()}
        return value

    def get_action(self, action_ref):
        self._check('reads')
        c = self._center
        action = c.workspace.get_action(action_ref)
        intent = c.workspace.requests[action.request_ref]
        return self._visible({'action': action, 'request': intent,
                'result': c.entry_for(intent.result_ref) if intent.result_ref else None})

    async def query_request(self, request_ref, wait=None):
        self._check('reads')
        c = self._center
        c.gateway.waiters[request_ref] = self.run_id, self.lease
        return self._visible(c.gateway.get_request(request_ref))

    def query_operation(self, operation_ref):
        self._check('reads')
        return self._visible(self._center.gateway.get_operation(operation_ref))

    def cancel_operation(self, command_id, operation_ref, reason=''):
        self._check('calls')
        c = self._center
        command = c.workspace.prepare_command(self.run_id, self.lease, command_id, 'cancel', (operation_ref, reason))
        if command.status == 'applied':
            return self._visible(command.reply)
        reply = c.gateway.cancel(operation_ref)
        c.workspace.record_command_reply(command_id, reply)
        c.emit('command_applied', command_id, 'cancel')
        return self._visible(reply)

    def update_attention(self, command_id, patch, expected_version):
        self._check('writes')
        c = self._center
        command = c.workspace.prepare_command(self.run_id, self.lease, command_id, 'attention', (patch, expected_version))
        if command.status == 'applied':
            return command.reply
        try:
            reply = c.update_attention(patch, expected_version)
        except WorkspaceError as exc:
            from ..contracts.data import Rejected, ProtocolError
            reply = Rejected(ProtocolError(exc.code, exc.message))
        c.workspace.record_command_reply(command_id, reply)
        c.emit('command_applied', command_id, 'attention')
        return reply

    def get_command(self, command_id):
        self._check('reads')
        return self._visible(self._center.workspace.get_command(command_id))

    def abandon_action(self, action_ref, reason, expected_version=None):
        self._check('writes')
        store = self._center.workspace
        action = store.get_action(action_ref)
        return store.abandon_action(self.run_id, self.lease, action_ref,
                                    action.version if expected_version is None else expected_version, reason)

    def request_continuation(self, spec):
        self._check('writes')
        return self._center.workspace.stage_continuation(self.run_id, self.lease, spec)

    def append_assignment(self, entry_refs):
        self._check('reads')
        return self._center.workspace.append_assignment(self.run_id, self.lease, entry_refs)
