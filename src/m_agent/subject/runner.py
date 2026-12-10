"""Bounded proposal loop. Final proposals are committed by the scheduler."""

from __future__ import annotations

import asyncio
import inspect

from m_agent.contracts.data import Rejected
from m_agent.contracts.control import GatewayReply
from m_agent.contracts.interfaces import Clock, SystemClock
from m_agent.contracts.subject import (Command, CommandResult, Proposal,
    ReasoningAdapter, ReasoningFailure, SubjectRunInput, SubjectRunResult, SubjectServices)
from m_agent.contracts.workspace import WorkspaceError
from .context import ContextBuilder, ServiceHistory


class SubjectRunFailure(Exception):
    def __init__(self, code: str, message: str = "") -> None:
        self.code = code
        self.message = message or code
        super().__init__(f"{code}: {self.message}")


class ProposalValidator:
    METHODS = frozenset({"read_workspace", "read_pss", "adopt_observation",
        "save_workspace", "prepare_action", "invoke_action", "get_action",
        "query_request", "query_operation", "cancel_operation", "update_attention",
        "get_command", "abandon_action", "request_continuation", "append_assignment"})

    def validate(self, proposal: object, max_commands: int) -> Proposal:
        if type(proposal) is not Proposal:
            raise WorkspaceError("invalid_proposal", "Expected a structured Proposal")
        if type(proposal.commands) is not tuple or len(proposal.commands) > max_commands:
            raise WorkspaceError("invalid_proposal", "Command batch exceeds its limit")
        for command in proposal.commands:
            if type(command) is not Command or type(command.method) is not str or command.method not in self.METHODS:
                raise WorkspaceError("invalid_command", "Command is not a controlled service")
            if type(command.args) is not tuple or type(command.kwargs) is not tuple:
                raise WorkspaceError("invalid_command", "Arguments must use bounded tuples")
            if len(command.args) > 8 or len(command.kwargs) > 16:
                raise WorkspaceError("invalid_command", "Too many command arguments")
            keys = []
            for item in command.kwargs:
                if type(item) is not tuple or len(item) != 2 or type(item[0]) is not str:
                    raise WorkspaceError("invalid_command", "Malformed named argument")
                keys.append(item[0])
            if len(keys) != len(set(keys)):
                raise WorkspaceError("invalid_command", "Duplicate named argument")
        result = proposal.result
        if result is not None:
            if type(result) is not SubjectRunResult or result.reason not in {"settled", "waiting", "budget_yield"}:
                raise WorkspaceError("invalid_result", "Malformed final result")
            if (type(result.processed_entry_ids) is not tuple
                    or type(result.deferred_entries) is not tuple
                    or type(result.continuations) is not tuple
                    or type(result.cancel_continuation_ids) is not tuple):
                raise WorkspaceError("invalid_result", "Result collections must be tuples")
            processed = result.processed_entry_ids
            if any(type(item) is not str for item in processed) or len(set(processed)) != len(processed):
                raise WorkspaceError("invalid_result", "Processed entries must be unique identities")
            deferred = result.deferred_entries
            if any(type(item) is not tuple or len(item) != 2 or
                   any(type(part) is not str for part in item) for item in deferred):
                raise WorkspaceError("invalid_result", "Malformed deferred entry")
            deferred_ids = [item[0] for item in deferred]
            if len(set(deferred_ids)) != len(deferred_ids) or set(processed).intersection(deferred_ids):
                raise WorkspaceError("invalid_result", "Processed and deferred entries must be disjoint")
        if not proposal.commands and result is None:
            raise WorkspaceError("no_progress", "Proposal has no command or end result")
        return proposal


class SubjectRunner:
    def __init__(self, adapter: ReasoningAdapter, *, clock: Clock | None = None,
                 context_builder: ContextBuilder | None = None,
                 validator: ProposalValidator | None = None) -> None:
        self.adapter = adapter
        self.clock = clock or SystemClock()
        self.context_builder = context_builder or ContextBuilder()
        self.validator = validator or ProposalValidator()

    async def run(self, input: SubjectRunInput, services: SubjectServices) -> SubjectRunResult:
        feedback: tuple[CommandResult, ...] = ()
        repairs = 0
        staged = {}
        history = ServiceHistory(max_bytes=min(32768, input.budget.max_context_bytes))

        def yielded() -> SubjectRunResult:
            return SubjectRunResult(continuations=tuple(staged.values()), reason="budget_yield")

        for step in range(input.budget.max_steps):
            if self.clock.monotonic() >= input.budget.deadline:
                return yielded()
            context = self.context_builder.build(input, feedback, step=step, history=history)
            try:
                proposal = await self.adapter.propose(context, Proposal, input.budget)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                # A failing external reasoning adapter is a bounded run failure.
                proposal = ReasoningFailure("reasoning_exception", f"{type(error).__name__}: {str(error)[:1024]}")
            if self.clock.monotonic() >= input.budget.deadline:
                return yielded()
            try:
                if isinstance(proposal, ReasoningFailure):
                    if not proposal.retryable:
                        raise SubjectRunFailure(proposal.code, proposal.message)
                    raise WorkspaceError(proposal.code, proposal.message)
                proposal = self.validator.validate(proposal, input.budget.max_proposal_commands)
            except WorkspaceError as error:
                repairs += 1
                if repairs > input.budget.max_repairs:
                    raise SubjectRunFailure(error.code, error.message) from error
                feedback = (CommandResult("propose", "error", code=error.code, message=error.message),)
                continue

            results = []
            failed = False
            for command in proposal.commands:
                if self.clock.monotonic() >= input.budget.deadline:
                    return yielded()
                arguments = {"args": command.args, "kwargs": dict(command.kwargs)}
                try:
                    method = getattr(services, command.method)
                    try:
                        bound = inspect.signature(method).bind(*command.args, **dict(command.kwargs))
                        arguments = dict(bound.arguments)
                    except TypeError as error:
                        raise WorkspaceError("invalid_arguments", str(error)) from error
                    value = method(*command.args, **dict(command.kwargs))
                    if inspect.isawaitable(value):
                        value = await value
                    if isinstance(value, Rejected):
                        raise WorkspaceError(value.error.code, value.error.message)
                    if isinstance(value, GatewayReply):
                        if isinstance(value.subsystem_reply, Rejected):
                            rejection = value.subsystem_reply.error
                            raise WorkspaceError(rejection.code, rejection.message)
                        if (value.gateway_error and value.gateway_error not in {
                                "acceptance_unknown", "delivery_pending", "receipt_identity_mismatch", "invalid_reply"}
                                and not value.gateway_error.startswith("query_unknown:")):
                            raise WorkspaceError(value.gateway_error)
                    results.append(CommandResult(command.method, "ok", value))
                    history.append(step, arguments, results[-1])
                    if command.method == "request_continuation":
                        spec = command.args[0] if command.args else dict(command.kwargs)["spec"]
                        staged[spec.continuation_id] = spec
                except WorkspaceError as error:
                    results.append(CommandResult(command.method, "error", code=error.code, message=error.message))
                    history.append(step, arguments, results[-1])
                    failed = True
                    repairs += 1
                    if repairs > input.budget.max_repairs:
                        raise SubjectRunFailure(error.code, error.message) from error
                    break  # Later commands must not assume this command succeeded.
            feedback = tuple(results)
            if self.clock.monotonic() >= input.budget.deadline:
                return yielded()
            if not failed and proposal.result is not None:
                return proposal.result
        return yielded()
