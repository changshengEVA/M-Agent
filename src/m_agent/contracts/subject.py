"""Public, immutable subject input and structured decision contracts.

The scheduler supplies the lease to services.  It is deliberately absent from
the model context: model output cannot create a valid execution credential.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from typing import Literal, Protocol

from .workspace import ContinuationSpec, RunBudget, RunTrigger, WorkspacePatch


@dataclass(frozen=True)
class SubjectRunInput:
    run_id: str
    lease: str
    trigger: RunTrigger
    assigned_entries: tuple[str, ...]
    pss: object | None
    workspace_view: object
    budget: RunBudget
    capabilities: tuple[object, ...] = ()


@dataclass(frozen=True)
class SubjectRunResult:
    """An end proposal; only a successful scheduler commit makes it final."""

    patch: WorkspacePatch = field(default_factory=WorkspacePatch)
    processed_entry_ids: tuple[str, ...] = ()
    deferred_entries: tuple[tuple[str, str], ...] = ()
    continuations: tuple[ContinuationSpec, ...] = ()
    cancel_continuation_ids: tuple[str, ...] = ()
    reason: Literal["settled", "waiting", "budget_yield"] = "settled"


@dataclass(frozen=True)
class Command:
    """One explicit call on SubjectServices, never on a subsystem instance."""

    method: str
    args: tuple[object, ...] = ()
    kwargs: tuple[tuple[str, object], ...] = ()


@dataclass(frozen=True)
class Proposal:
    commands: tuple[Command, ...] = ()
    result: SubjectRunResult | None = None


@dataclass(frozen=True)
class ReasoningFailure:
    code: str
    message: str
    retryable: bool = True


@dataclass(frozen=True)
class CommandResult:
    method: str
    status: Literal["ok", "error"]
    value: object | None = None
    code: str | None = None
    message: str | None = None


@dataclass(frozen=True)
class ModelContext:
    """The entire model-visible input, including provenance and omissions.

    ``data`` returns a fresh JSON value for scripted adapters.  No unbounded
    workspace object or private service reference is accessible through it.
    """

    run_id: str
    text: str
    byte_count: int
    truncated: bool

    @property
    def data(self) -> dict:
        return json.loads(self.text)


class ReasoningAdapter(Protocol):
    async def propose(self, context: ModelContext, output_schema: type[Proposal],
                      budget: RunBudget) -> Proposal | ReasoningFailure: ...


class SubjectServices(Protocol):
    """Implementations bind these calls to one live lease and account budget."""

    def read_workspace(self, query: object, cursor: object = None,
                       limits: object = None) -> object: ...
    def read_pss(self) -> object: ...
    def adopt_observation(self, ref: object) -> object: ...
    def save_workspace(self, patch: WorkspacePatch) -> object: ...
    def prepare_action(self, draft: object) -> object: ...
    async def invoke_action(self, action_ref: object, wait: object = None) -> object: ...
    def get_action(self, action_ref: object) -> object: ...
    async def query_request(self, request_ref: object, wait: object = None) -> object: ...
    def query_operation(self, operation_ref: object) -> object: ...
    def cancel_operation(self, command_id: str, operation_ref: object,
                         reason: str = "") -> object: ...
    def update_attention(self, command_id: str, patch: object,
                         expected_version: int) -> object: ...
    def get_command(self, command_id: str) -> object: ...
    def abandon_action(self, action_ref: object, reason: str) -> object: ...
    def request_continuation(self, spec: ContinuationSpec) -> object: ...
    def append_assignment(self, entry_refs: tuple[str, ...]) -> object: ...
