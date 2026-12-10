"""Single effective run, object-version commits and bounded trigger chains."""
from __future__ import annotations

import asyncio
from ..contracts.subject import SubjectRunInput
from ..contracts.workspace import RunBudget, RunTrigger, ViewLimits, WorkspaceError, WorkspaceQuery
from .subject_services import SubjectServices


class SubjectScheduler:
    def __init__(self, center):
        self.center = center
        self.task = None
        self.chain_runs = {}
        self.chain_next = {}
        self.chain_suspended = set()
        self.retry_due = {}

    @property
    def current_run(self):
        return self.center.workspace.active_run

    def interrupt(self, reason='interrupted'):
        run = self.current_run
        if run and run.status == 'active':
            self.center.workspace.revoke_run(run.run_id, reason)
            self.center.emit('run_revoked', run.run_id, details=reason)
            if self.task and not self.task.done():
                self.task.cancel()
        return self.current_run

    def _condition(self, condition):
        c = self.center
        if condition.kind == 'flow_terminal':
            flow = c.workspace.flows.get(condition.ref)
            return flow is not None and flow.status in c.terminal_flows
        if condition.kind == 'request_terminal':
            request = c.workspace.requests.get(condition.ref)
            return request is not None and (request.result_ref is not None or request.status in ('abandoned', 'not_dispatched', 'rejected'))
        return False

    def _available(self, chain):
        c = self.center
        if self.chain_runs.get(chain, 0) >= c.config.chain_max_runs:
            if chain not in self.chain_suspended:
                self.chain_suspended.add(chain)
                c.emit('chain_suspended', chain, details='chain_budget_exhausted')
                for entry in c.workspace.inbox.values():
                    if entry.chain_id == chain and not entry.processed and not entry.assigned_run:
                        c.workspace.set_eligibility(entry.entry_id, False, 'chain_budget_exhausted')
            return False
        return c.clock.monotonic() + 1e-9 >= self.chain_next.get(chain, 0)

    def tick(self):
        c = self.center
        run = self.current_run
        if run:
            if run.status == 'active' and c.clock.monotonic() >= run.budget.deadline:
                self.interrupt('run_timeout')
            return
        if c.runner is None or c.phase != 'running':
            return
        now = c.clock.monotonic()
        ready = []
        for record in c.workspace.continuations.values():
            spec = record.spec
            if (record.status == 'active' and spec.not_before <= now + 1e-9 and self._available(spec.chain_id)
                    and (not spec.any_of or any(self._condition(condition) for condition in spec.any_of))):
                ready.append(spec)
        candidates = c.workspace.pending_entries(c.config.run_max_assignments)
        first = next((entry for entry in candidates if self._available(entry.chain_id)), None)
        retry_chain = next((chain for chain, due in self.retry_due.items()
                            if due <= now + 1e-9 and self._available(chain)), None)
        chain = first.chain_id if first else ready[0].chain_id if ready else retry_chain
        if chain is None:
            return
        entries = tuple(e.entry_id for e in candidates if e.chain_id == chain)
        continuations = tuple(s.continuation_id for s in ready if s.chain_id == chain)[:16]
        deferred = tuple(e.entry_id for e in c.workspace.inbox.values()
                         if not e.processed and e.assigned_run is None and e.chain_id == chain
                         and e.deferred_reason in continuations)
        entries = tuple(dict.fromkeys(entries + deferred))[:c.config.run_max_assignments]
        config = c.config
        budget = RunBudget(now + config.run_timeout_ms / 1000, max_steps=config.run_max_steps,
            max_calls=config.run_max_calls, max_reads=config.run_max_reads, max_writes=config.run_max_writes,
            max_context_bytes=config.run_context_bytes, max_assignments=config.run_max_assignments)
        trigger = RunTrigger(chain, 'continuation' if continuations else 'entries' if entries else 'host', entries, continuations)
        try:
            run = c.workspace.claim_run(entries, budget, trigger, continuations)
            if run is None:
                return
            self.chain_runs[chain] = self.chain_runs.get(chain, 0) + 1
            self.retry_due.pop(chain, None)
            self.chain_next[chain] = now + config.continuation_min_interval_ms / 1000
            view = c.workspace.build_view(run.run_id, run.lease,
                WorkspaceQuery(('inbox', 'affairs', 'actions', 'activities', 'flows', 'requests')),
                ViewLimits(max_records=64, max_bytes=config.run_context_bytes))
            input = SubjectRunInput(run.run_id, run.lease, trigger, run.assigned_entries,
                c.get_latest_pss(), view, budget,
                tuple((d.subsystem_id, cap) for d in c.descriptors.values() for cap in d.capabilities))
            services = SubjectServices(c, run)
            self.task = asyncio.create_task(self._run(input, services))
            c.emit('run_claimed', run.run_id, chain, *entries)
        except WorkspaceError as exc:
            if self.current_run:
                c.workspace.release_run(self.current_run.run_id, exc.code)
                c.workspace.finish_run(self.current_run.run_id)
            c.emit('run_admission_failed', details=exc.code)

    async def _run(self, input, services):
        c = self.center
        retry = False
        try:
            result = await c.runner.run(input, services)
            before = services.monitor_before(result.patch)
            c.workspace.commit_run(input.run_id, input.lease, result)
            services.monitor_commit(result.patch, before, 'commit_run')
            c.emit('run_committed', input.run_id, details=result.reason)
        except asyncio.CancelledError:
            retry = True
            c.workspace.release_run(input.run_id, c.workspace.runs[input.run_id].end_reason or 'interrupted')
            c.emit('run_released', input.run_id, details='interrupted')
        except Exception as exc:
            retry = True
            reason = getattr(exc, 'code', type(exc).__name__)
            c.workspace.release_run(input.run_id, reason)
            c.emit('run_released', input.run_id, details=str(exc))
        finally:
            c.workspace.finish_run(input.run_id)
            if retry and not input.assigned_entries:
                self.retry_due[input.trigger.chain_id] = c.clock.monotonic() + c.config.continuation_min_interval_ms / 1000
            # Authorizations expire; original initiator facts and effects remain.
            for ref, waiter in tuple(c.gateway.waiters.items()):
                if waiter[0] == input.run_id:
                    c.gateway.waiters.pop(ref, None)
            c.emit('run_exited', input.run_id)
