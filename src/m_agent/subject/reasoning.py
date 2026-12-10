"""Replaceable reasoning boundary and deterministic decision-only adapter."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Iterable

from m_agent.contracts.subject import ModelContext, Proposal, ReasoningFailure
from m_agent.contracts.workspace import RunBudget


class ScriptedReasoningAdapter:
    """Replay proposals or call a function with ``(context, step)``.

    The script receives only the bounded context. It returns decisions; the
    real runner and bound services perform all reads, writes, and execution.
    A fresh adapter has no knowledge of previous runs unless the workspace
    view supplies it. Exhaustion is an explicit failure, never fake success.
    """

    def __init__(self, script: Callable | Iterable[Proposal | ReasoningFailure]) -> None:
        self._callback = script if callable(script) else None
        self._iterator = None if self._callback else iter(script)
        self.calls = 0

    async def propose(self, context: ModelContext, output_schema: type[Proposal],
                      budget: RunBudget) -> Proposal | ReasoningFailure:
        step = self.calls
        self.calls += 1
        if self._callback is None:
            try:
                return next(self._iterator)
            except StopIteration:
                return ReasoningFailure("script_exhausted", "No scripted decision remains", False)
        signature = inspect.signature(self._callback)
        try:
            signature.bind(context, step)
        except TypeError:
            signature.bind(context)
            value = self._callback(context)
        else:
            value = self._callback(context, step)
        return await value if inspect.isawaitable(value) else value
