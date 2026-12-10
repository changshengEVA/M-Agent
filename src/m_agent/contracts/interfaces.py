"""Structural interfaces for independent subsystems and their host dependencies."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Mapping, Protocol, runtime_checkable

from .data import (Accepted, AckResult, CapabilityRequest, Completed, Failed,
                   Found, Incomplete, InputReceipt, OperationReceipt, OperationRef,
                   OperationSnapshot, Pending, Ready, Rejected, ReportRef,
                   RequestRef, RequestSnapshot, SampleBatch, StopOptions, Stopped,
                   SubsystemDescriptor, UserTextInput, WaitOptions, CancelReply)


class Clock(Protocol):
    def now(self) -> datetime: ...
    def monotonic(self) -> float: ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(timezone.utc)

    def monotonic(self) -> float:
        return time.monotonic()


@dataclass(frozen=True)
class HostContext:
    config: Mapping[str, object] = field(default_factory=dict)
    adapters: Mapping[str, object] = field(default_factory=dict)
    clock: Clock = field(default_factory=SystemClock)
    logger: logging.Logger = field(default_factory=lambda: logging.getLogger("m_agent"))


@runtime_checkable
class Subsystem(Protocol):
    @property
    def descriptor(self) -> SubsystemDescriptor: ...
    async def start(self, context: HostContext) -> Ready | Failed: ...
    async def stop(self, options: StopOptions) -> Stopped | Incomplete | Rejected: ...
    def sample(self, max_reports: int) -> SampleBatch | Rejected: ...
    def ack_reports(self, report_refs: tuple[ReportRef, ...]) -> AckResult | Rejected: ...
    def get_request(self, request_ref: RequestRef) -> Found[RequestSnapshot] | Rejected: ...


@runtime_checkable
class PerceptionSubsystem(Subsystem, Protocol):
    def accept(self, input: UserTextInput) -> Accepted[InputReceipt] | Rejected: ...


@runtime_checkable
class ExecutionSubsystem(Subsystem, Protocol):
    """Required methods depend on each capability's declared call mode."""


@runtime_checkable
class DirectExecution(ExecutionSubsystem, Protocol):
    async def call(self, request: CapabilityRequest, wait: WaitOptions = WaitOptions()) -> Completed | Pending | Rejected: ...


@runtime_checkable
class BackgroundExecution(ExecutionSubsystem, Protocol):
    def submit(self, request: CapabilityRequest) -> Accepted[OperationReceipt] | Rejected: ...
    def get_operation(self, operation_ref: OperationRef) -> Found[OperationSnapshot] | Rejected: ...


@runtime_checkable
class CancellableExecution(BackgroundExecution, Protocol):
    def cancel(self, operation_ref: OperationRef) -> CancelReply | Rejected: ...


@runtime_checkable
class MemorySubsystem(Subsystem, Protocol):
    async def ingest(self, request: CapabilityRequest, wait: WaitOptions = WaitOptions()) -> Completed | Pending | Rejected: ...
    async def retrieve(self, request: CapabilityRequest, wait: WaitOptions = WaitOptions()) -> Completed | Pending | Rejected: ...
