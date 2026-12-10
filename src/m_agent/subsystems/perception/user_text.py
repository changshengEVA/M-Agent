"""Accepts user text without assigning affairs or interpreting instructions."""

from uuid import uuid4

from ...contracts.data import (Accepted, CapabilityDescriptor, CapabilityRequest,
    InputReceipt, InputReceived, Limits, Rejected, SchemaRef, SubsystemDescriptor, UserTextInput)
from ...contracts.validation import encode, identifier, nonblank, validate
from ..base import BaseSubsystem, rejected


class UserTextSubsystem(BaseSubsystem):
    def __init__(self, subsystem_id: str = "perception.user_text", limits: Limits | None = None) -> None:
        cap = CapabilityDescriptor("user_text.receive", "Accept and retain the user's original text",
                                   "accept", "receipt", SchemaRef("UserTextInput"), SchemaRef("InputReceived"))
        super().__init__(SubsystemDescriptor(subsystem_id, uuid4().hex, "perception", (cap,)), limits)

    def _normalize(self, capability, arguments):
        identifier(arguments.input_id, "input_id")
        identifier(arguments.source.channel, "channel")
        identifier(arguments.source.session_id, "session_id")
        if arguments.source.sender_ref is not None:
            identifier(arguments.source.sender_ref, "sender_ref")
        nonblank(arguments.text, 32768)
        # Leave space for IDs, timestamps and the report envelope before admission.
        if len(encode(arguments)) + 2048 > self.limits.max_report_bytes:
            raise ValueError("Input will not fit in a retained report")
        return arguments

    def accept(self, input: UserTextInput) -> Accepted[InputReceipt] | Rejected:
        try:
            validate(input, UserTextInput)
        except ValueError as exc:
            return rejected("invalid_argument", str(exc))
        admission = self._admit(CapabilityRequest(input.input_id, "user_text.receive", input), "user_text.receive")
        if isinstance(admission, Rejected):
            return admission
        record, created = admission
        if created:
            report = self._make_report(record, InputReceived(input, record.accepted_at), "input.received")
            self._publish(record, report, "succeeded")
        return Accepted(InputReceipt(record.ref, input.input_id, record.report.report_id, record.accepted_at))

    def _domain_state(self):
        return (("accepted_input_count", len(self._requests)),)
