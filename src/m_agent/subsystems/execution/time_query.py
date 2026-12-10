"""A direct clock query; repeated request IDs retain the original clock reading."""

from datetime import timezone
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ...contracts.data import (CapabilityDescriptor, CapabilityRequest, Limits,
    ResultPayload, SchemaRef, SubsystemDescriptor, TimeArguments, TimeValue, WaitOptions)
from ..base import BaseSubsystem, RequestRecord


def resolve_timezone(name: str):
    if name == "UTC":
        return timezone.utc
    try:
        return ZoneInfo(name)
    except (ValueError, ZoneInfoNotFoundError):
        raise ValueError(f"Timezone is unavailable: {name}") from None


class TimeQuerySubsystem(BaseSubsystem):
    def __init__(self, subsystem_id: str = "execution.time", limits: Limits | None = None) -> None:
        cap = CapabilityDescriptor("clock.now", "Read one clock instant in the requested timezone",
                                   "call", "direct", SchemaRef("TimeArguments"), SchemaRef("TimeValue"),
                                   default_wait_ms=1000, max_wait_ms=5000)
        super().__init__(SubsystemDescriptor(subsystem_id, uuid4().hex, "execution", (cap,)), limits)
        self._default_timezone = "UTC"

    async def _initialize(self) -> None:
        name = self._context.config.get("default_timezone", "UTC")
        if not isinstance(name, str):
            raise ValueError("default_timezone must be a string")
        resolve_timezone(name)
        self._default_timezone = name

    def _normalize(self, capability: str, arguments: TimeArguments) -> TimeArguments:
        name = self._default_timezone if arguments.timezone is None else arguments.timezone
        if len(name) > 128:
            raise ValueError("Timezone name is too long")
        resolve_timezone(name)
        return TimeArguments(name)

    async def call(self, request: CapabilityRequest, wait: WaitOptions = WaitOptions()):
        return await self._direct(request, "clock.now", wait)

    async def _execute(self, record: RequestRecord) -> None:
        instant = self._clock.now().astimezone(timezone.utc)
        name = record.arguments.timezone
        self._finish(record, ResultPayload("succeeded", TimeValue(instant, instant.astimezone(resolve_timezone(name)), name)))

    def _domain_state(self):
        return (("default_timezone", self._default_timezone),)
