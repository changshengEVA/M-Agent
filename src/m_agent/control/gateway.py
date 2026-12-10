"""The sole capability boundary; owned dispatch tasks survive their waiters."""
from __future__ import annotations

import asyncio
from ..clock import wait_for
from ..contracts.control import GatewayReply
from ..contracts.data import (Accepted, CapabilityRequest, Completed, Found, Pending,
    InputReceipt, OperationRef, OperationReceipt, ProtocolError, Rejected, RequestRef, WaitOptions)
from ..contracts.validation import encode, identifier, validate
from ..contracts.workspace import RequestIntent, WorkspaceError


def reject(code, message=''):
    return GatewayReply(Rejected(ProtocolError(code, message[:256])), gateway_error=code)


class CapabilityGateway:
    def __init__(self, center):
        self.center = center
        self.tasks = {}
        self.waiters = {}
        self.query_due = {}
        self.query_attempts = {}

    def binding(self, sid, capability):
        c = self.center
        if sid not in c.descriptors:
            raise WorkspaceError('unmanaged_source', sid)
        try:
            return c.registry.resolve(sid, capability)
        except KeyError as exc:
            raise WorkspaceError('unsupported_capability', capability) from exc

    def validate_request(self, sid, request):
        validate(request, CapabilityRequest)
        identifier(request.request_id)
        if request.context_ref is not None:
            identifier(request.context_ref)
        binding = self.binding(sid, request.capability)
        self.center.registry.schemas.validate(binding.capability.input_schema, request.arguments)
        if binding.capability.entrypoint == 'accept':
            raise WorkspaceError('invalid_entrypoint', 'Use accept_text')
        return binding

    def _authorize(self, authorization):
        c = self.center
        if isinstance(authorization, tuple):
            c.workspace.check_lease(*authorization)
            if c.phase != 'running':
                raise WorkspaceError('stopping')
        elif isinstance(authorization, str) and authorization.startswith('flow:'):
            flow = c.workspace.flows.get(authorization[5:])
            if flow is None or flow.status in c.terminal_flows:
                raise WorkspaceError('invalid_flow_authorization')
        elif authorization != 'host' or c.phase != 'running':
            raise WorkspaceError('stopping' if c.phase == 'stopping' else 'not_ready')

    def accept_text(self, subsystem_id, input):
        c = self.center
        try:
            self._authorize('host')
            desc = c.descriptors[subsystem_id]
            caps = tuple(cap for cap in desc.capabilities if cap.entrypoint == 'accept')
            if len(caps) != 1:
                raise WorkspaceError('invalid_entrypoint')
            c.registry.schemas.validate(caps[0].input_schema, input)
            identifier(input.input_id)
            ref = RequestRef(subsystem_id, desc.instance_id, input.input_id)
            old = c.workspace.requests.get(ref)
            intent = RequestIntent(ref, caps[0].name, input, 'host', chain_id='input:' + input.input_id + ':' + subsystem_id)
            count = sum(b.source_id == subsystem_id for b in c.bindings)
            downstream = sum(c.effective_limits[b.target_id].max_report_bytes for b in c.bindings
                             if b.source_id == subsystem_id)
            metadata = len(encode(input)) * 2 + 8192
            c.workspace.reserve_intent(intent, c.effective_limits[subsystem_id].max_report_bytes,
                downstream_count=count, downstream_bytes=downstream, flow_count=count,
                flow_bytes=count * metadata, intent_count=count, intent_bytes=count * metadata)
            if old and old.status not in ('prepared', 'rejected'):
                if old.result_ref:
                    entry = c.entry_for(old.result_ref)
                    payload = entry.report.payload
                    receipt = InputReceipt(ref, input.input_id, entry.report.report_id, payload.received_at)
                    return GatewayReply(Accepted(receipt), 'received', ref, entry_id=entry.entry_id)
                if isinstance(old.reply, Accepted) and isinstance(old.reply.receipt, InputReceipt):
                    return GatewayReply(old.reply, 'awaiting_result', ref)
                return self.get_request(ref)
            c.workspace.record_dispatch(ref, 'host')
            c.emit('dispatch', repr(ref))
            try:
                reply = c.registry.get(subsystem_id).accept(input)
            except Exception as exc:
                c.workspace.record_reply(ref, status='acceptance_unknown', error=str(exc)[:256])
                return GatewayReply(request_ref=ref, delivery_state='awaiting_result', gateway_error='acceptance_unknown')
            if isinstance(reply, Accepted):
                if not isinstance(reply.receipt, InputReceipt) or reply.receipt.request_ref != ref or reply.receipt.input_id != input.input_id:
                    c.workspace.record_reply(ref, status='acceptance_unknown', error='receipt_identity_mismatch')
                    return GatewayReply(request_ref=ref, delivery_state='awaiting_result', gateway_error='receipt_identity_mismatch')
            elif not isinstance(reply, Rejected):
                c.workspace.record_reply(ref, status='acceptance_unknown', error='invalid_reply')
                return GatewayReply(request_ref=ref, delivery_state='awaiting_result', gateway_error='invalid_reply')
            c.workspace.record_reply(ref, status='rejected' if isinstance(reply, Rejected) else 'accepted', reply=reply,
                                     release=isinstance(reply, Rejected))
            c.emit('reply', repr(ref), details=type(reply).__name__)
            return GatewayReply(reply, 'not_applicable' if isinstance(reply, Rejected) else 'awaiting_result', ref)
        except (WorkspaceError, ValueError, KeyError, TypeError) as exc:
            return reject(getattr(exc, 'code', 'invalid_argument'), str(exc))

    async def invoke(self, subsystem_id, request, wait=WaitOptions(), *, _authorization='host'):
        c = self.center
        try:
            self._authorize(_authorization)
            binding = self.validate_request(subsystem_id, request)
            wait = wait or WaitOptions()
            validate(wait, WaitOptions)
            cap = binding.capability
            if cap.call_mode == 'direct' and wait.wait_timeout_ms is not None and not 0 < wait.wait_timeout_ms <= cap.max_wait_ms:
                raise WorkspaceError('invalid_argument', 'Waiting budget out of range')
            if cap.call_mode != 'direct' and wait.wait_timeout_ms is not None:
                raise WorkspaceError('invalid_argument', 'Background submission has no completion wait')
            ref = RequestRef(subsystem_id, c.descriptors[subsystem_id].instance_id, request.request_id)
            intent = c.workspace.requests.get(ref)
            if intent is None:
                if _authorization != 'host':
                    raise WorkspaceError('intent_required')
                intent = RequestIntent(ref, request.capability, request.arguments, 'host',
                                       context_ref=request.context_ref, chain_id='host:' + request.request_id)
                c.workspace.reserve_intent(intent, c.effective_limits[subsystem_id].max_report_bytes)
            elif (intent.capability, encode(intent.arguments), intent.context_ref) != (
                    request.capability, encode(request.arguments), request.context_ref):
                raise WorkspaceError('id_conflict', 'Request parameters are fixed')
            if intent.status == 'rejected' and ref not in c.workspace.reservations:
                c.workspace.reserve_intent(intent, c.effective_limits[subsystem_id].max_report_bytes)
            if intent.status in ('abandoned', 'not_dispatched'):
                raise WorkspaceError('request_closed', 'This stable request has been explicitly closed')
            if isinstance(_authorization, tuple):
                self.waiters[ref] = _authorization
            if intent.result_ref:
                entry = c.entry_for(intent.result_ref)
                self._assign(ref, entry)
                return GatewayReply(Completed(entry.report), 'received', ref, entry_id=entry.entry_id)
            task = self.tasks.get(ref)
            if (task is None or task.done()) and intent.status not in ('prepared', 'rejected'):
                # Lost waiters and replies never authorize a second execution.
                # Reconcile the retained identity, including acceptance unknown.
                return self.get_request(ref)
            if task is None or (task.done() and intent.status in ('prepared', 'rejected')):
                task = asyncio.create_task(self._dispatch(ref, binding, request, wait, _authorization))
                self.tasks[ref] = task
            if cap.call_mode == 'direct' and wait.wait_timeout_ms is not None:
                try:
                    return await wait_for(c.clock, asyncio.shield(task), wait.wait_timeout_ms / 1000)
                except asyncio.TimeoutError:
                    return GatewayReply(request_ref=ref, delivery_state='awaiting_result', gateway_error='wait_timeout')
            return await asyncio.shield(task)
        except (WorkspaceError, ValueError, KeyError, TypeError) as exc:
            return reject(getattr(exc, 'code', 'invalid_argument'), str(exc))

    async def _dispatch(self, ref, binding, request, wait, authorization):
        c = self.center
        try:
            self._authorize(authorization)  # checked at the actual dispatch point
        except WorkspaceError as exc:
            return reject(exc.code, exc.message)
        c.workspace.record_dispatch(ref, authorization[0] if isinstance(authorization, tuple) else authorization)
        c.emit('dispatch', repr(ref))
        try:
            method = getattr(binding.instance, binding.capability.entrypoint)
            reply = await method(request, wait) if binding.capability.call_mode == 'direct' else method(request)
        except Exception as exc:
            c.workspace.record_reply(ref, status='acceptance_unknown', error=str(exc)[:256])
            c.emit('acceptance_unknown', repr(ref), details=str(exc)[:256])
            return GatewayReply(request_ref=ref, delivery_state='awaiting_result', gateway_error='acceptance_unknown')
        c.emit('reply', repr(ref), details=type(reply).__name__)
        if isinstance(reply, Completed):
            if (reply.report.subsystem_id, reply.report.instance_id, reply.report.request_id) != (ref.subsystem_id, ref.instance_id, ref.request_id):
                c.workspace.record_reply(ref, status='acceptance_unknown', error='result_identity_mismatch')
                return GatewayReply(request_ref=ref, delivery_state='awaiting_result', gateway_error='result_identity_mismatch')
            entry = c.receive(reply.report)
            if entry:
                self._assign(ref, entry)
            return GatewayReply(reply, 'received' if entry else 'delivery_pending', ref,
                                entry_id=entry.entry_id if entry else None)
        if isinstance(reply, Accepted) and isinstance(reply.receipt, OperationReceipt):
            if reply.receipt.request_ref != ref:
                c.workspace.record_reply(ref, status='acceptance_unknown', error='receipt_identity_mismatch')
                return GatewayReply(request_ref=ref, delivery_state='awaiting_result', gateway_error='receipt_identity_mismatch')
            c.workspace.record_reply(ref, status='accepted', reply=reply, operation_ref=reply.receipt.operation_ref)
        elif isinstance(reply, Pending):
            if reply.request_ref != ref:
                c.workspace.record_reply(ref, status='acceptance_unknown', error='receipt_identity_mismatch')
                return GatewayReply(request_ref=ref, delivery_state='awaiting_result', gateway_error='receipt_identity_mismatch')
            c.workspace.record_reply(ref, status='accepted', reply=reply)
        elif isinstance(reply, Rejected):
            c.workspace.record_reply(ref, status='rejected', reply=reply,
                release=c.workspace.requests[ref].flow_id is None)
        else:
            c.workspace.record_reply(ref, status='acceptance_unknown', error='invalid_reply')
            return GatewayReply(request_ref=ref, delivery_state='awaiting_result', gateway_error='invalid_reply')
        return GatewayReply(reply, 'not_applicable' if isinstance(reply, Rejected) else 'awaiting_result', ref)

    def _assign(self, ref, entry):
        if not entry or ref not in self.waiters:
            return
        run_id, lease = self.waiters[ref]
        try:
            self.center.workspace.append_assignment(run_id, lease, (entry.entry_id,))
        except WorkspaceError:
            pass  # reliable result remains eligible for a later run

    def get_request(self, ref):
        c = self.center
        try:
            if ref.subsystem_id not in c.descriptors or c.descriptors[ref.subsystem_id].instance_id != ref.instance_id:
                return reject('instance_mismatch')
            reply = c.registry.get(ref.subsystem_id).get_request(ref)
            if isinstance(reply, Found):
                snapshot = reply.value
                if snapshot.request_ref != ref:
                    return reject('instance_mismatch')
                entry = c.receive(snapshot.result_report) if snapshot.result_report else None
                if ref in c.workspace.requests and not snapshot.result_report:
                    c.workspace.record_reply(ref, status='accepted', operation_ref=snapshot.operation_ref)
                self._assign(ref, entry)
                return GatewayReply(reply, ('received' if entry else 'delivery_pending') if snapshot.result_report else 'awaiting_result',
                                    ref, entry_id=entry.entry_id if entry else None)
            return GatewayReply(reply, request_ref=ref)
        except Exception as exc:
            return GatewayReply(request_ref=ref, gateway_error='query_unknown:' + str(exc)[:128])

    def _operation_reply(self, ref, cancel=False):
        c = self.center
        if ref.subsystem_id not in c.descriptors or c.descriptors[ref.subsystem_id].instance_id != ref.instance_id:
            return reject('instance_mismatch')
        instance = c.registry.get(ref.subsystem_id)
        method = getattr(instance, 'cancel' if cancel else 'get_operation', None)
        if method is None:
            return reject('unsupported')
        try:
            reply = method(ref)
            snapshot = getattr(reply, 'snapshot', None) if cancel else getattr(reply, 'value', None)
            entry = None
            request_ref = None
            if snapshot:
                request_ref = snapshot.request.request_ref
                if snapshot.request.result_report:
                    entry = c.receive(snapshot.request.result_report)
                    self._assign(request_ref, entry)
            return GatewayReply(reply, ('received' if entry else 'delivery_pending') if snapshot and snapshot.request.result_report
                                else 'awaiting_result', request_ref, entry_id=entry.entry_id if entry else None)
        except Exception as exc:
            return GatewayReply(gateway_error='query_unknown:' + str(exc)[:128])

    def get_operation(self, ref):
        return self._operation_reply(ref)

    def cancel(self, ref):
        return self._operation_reply(ref, True)
