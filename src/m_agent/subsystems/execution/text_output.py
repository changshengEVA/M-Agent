"""Actual bounded conversation delivery; rendering and human reading are distinct."""
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from uuid import uuid4

from ...contracts.data import (CapabilityDescriptor, CapabilityRequest, Limits,
    ResultPayload, SchemaRef, SubsystemDescriptor, WaitOptions)
from ...contracts.validation import builtin_schemas, identifier, nonblank
from ..base import BaseSubsystem


@dataclass(frozen=True)
class MessageArguments:
    text: str
    reply_to: str
    file_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class MessageValue:
    message_id: str
    session_id: str
    text: str
    in_reply_to: str
    attachments: tuple[str, ...]
    created_at: datetime


@dataclass(frozen=True)
class ConversationMessage:
    message_id: str
    role: str
    text: str
    session_id: str
    created_at: datetime
    in_reply_to: str | None = None
    attachments: tuple[str, ...] = ()
    delivery: str = "stored"
    received_at: datetime | None = None


class MessageError(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


class MessageStore:
    """Single-owner, bounded ledger independent of model runs and browser tabs.

    Accepted user input IDs are also message IDs. Capacity rejects new records;
    there is no silent eviction that could invalidate deduplication or replies.
    """
    def __init__(self, *, max_messages=256, max_bytes=1048576, file_lookup=None):
        if type(max_messages) is not int or max_messages < 1 or type(max_bytes) is not int or max_bytes < 1:
            raise ValueError("Positive conversation limits required")
        self.max_messages, self.max_bytes = max_messages, max_bytes
        self.file_lookup = file_lookup or (lambda _: False)
        self._messages = {}
        self._bytes = 0

    @property
    def messages(self):
        return tuple(self._messages.values())

    def get(self, message_id):
        if message_id not in self._messages:
            raise MessageError("message_not_found", "No stored message has this ID")
        return self._messages[message_id]

    def _validate(self, text, session_id, file_ids):
        nonblank(text, 24000, "text")
        identifier(session_id, "session_id")
        if type(file_ids) is not tuple or len(file_ids) > 8 or len(set(file_ids)) != len(file_ids):
            raise MessageError("invalid_attachments", "Use up to eight distinct known file IDs")
        for file_id in file_ids:
            identifier(file_id, "file_id")
            if not self.file_lookup(file_id):
                raise MessageError("file_not_found", "Attachment is not a known actual file")

    def _cost(self, text, attachments):
        return len(text.encode("utf-8")) + sum(len(v.encode("utf-8")) for v in attachments) + 1024

    def _capacity(self, text, attachments):
        if len(self._messages) >= self.max_messages or self._bytes + self._cost(text, attachments) > self.max_bytes:
            raise MessageError("conversation_capacity_exceeded", "Conversation retention capacity exhausted")

    def check_input(self, message_id, text, session_id, file_ids=()):
        identifier(message_id, "input_id")
        self._validate(text, session_id, file_ids)
        old = self._messages.get(message_id)
        if old:
            if (old.role, old.text, old.session_id, old.attachments) != ("user", text, session_id, file_ids):
                raise MessageError("id_conflict", "Input ID already has different content")
        else:
            self._capacity(text, file_ids)

    def accept_input(self, message_id, text, session_id, file_ids=()):
        self.check_input(message_id, text, session_id, file_ids)
        if message_id not in self._messages:
            self._insert(ConversationMessage(message_id, "user", text, session_id,
                datetime.now(timezone.utc), attachments=file_ids, delivery="accepted"))
        return self._messages[message_id]

    def check_reply(self, arguments):
        original = self.get(arguments.reply_to)
        if original.role != "user":
            raise MessageError("invalid_reply_target", "reply_to must identify an accepted user input")
        self._validate(arguments.text, original.session_id, arguments.file_ids)
        return original

    def _insert(self, message):
        if message.message_id in self._messages:
            raise MessageError("id_conflict", "Message ID already exists")
        self._capacity(message.text, message.attachments)
        self._messages[message.message_id] = message
        self._bytes += self._cost(message.text, message.attachments)

    def acknowledge(self, message_ids):
        if type(message_ids) not in (list, tuple) or len(message_ids) > 64:
            raise MessageError("invalid_ack", "Acknowledge up to 64 existing assistant messages")
        for message_id in message_ids:
            if not isinstance(message_id, str) or self.get(message_id).role != "assistant":
                raise MessageError("invalid_ack", "Only assistant messages can be acknowledged")
        now = datetime.now(timezone.utc)
        for message_id in message_ids:
            item = self._messages[message_id]
            if item.received_at is None:
                self._messages[message_id] = replace(item, delivery="client_received", received_at=now)
        return {"acknowledged": list(message_ids), "meaning": "client_received_not_human_read"}

    def usage(self):
        return {"messages": len(self._messages), "max_messages": self.max_messages,
                "bytes": self._bytes, "max_bytes": self.max_bytes}


def register_text_output_schemas(catalog=None):
    catalog = catalog if catalog is not None else builtin_schemas()
    for model in (MessageArguments, MessageValue):
        ref = SchemaRef(model.__name__)
        try:
            current = catalog.resolve(ref)
        except ValueError:
            catalog.register(ref, model)
        else:
            if current is not model:
                raise ValueError("Conflicting message schema")
    return catalog


class TextOutputSubsystem(BaseSubsystem):
    def __init__(self, store, subsystem_id="execution.text", limits: Limits | None = None, *, schemas=None):
        cap = CapabilityDescriptor("message.send",
            "Send an actual assistant message to an accepted user input. reply_to is input.input_id, "
            "not inbox entry_id. file_ids attach only actual known files. Sending does not imply human reading.",
            "call", "direct", SchemaRef("MessageArguments"), SchemaRef("MessageValue"),
            default_wait_ms=1000, max_wait_ms=5000)
        super().__init__(SubsystemDescriptor(subsystem_id, uuid4().hex, "execution", (cap,)),
                         limits, register_text_output_schemas(schemas))
        self.store = store

    def _normalize(self, capability, arguments):
        self.store.check_reply(arguments)
        return arguments

    async def call(self, request: CapabilityRequest, wait: WaitOptions = WaitOptions()):
        return await self._direct(request, "message.send", wait)

    async def _execute(self, record):
        args = record.arguments
        original = self.store.check_reply(args)
        value = MessageValue(uuid4().hex, original.session_id, args.text, args.reply_to,
                             args.file_ids, self._clock.now())
        message = ConversationMessage(value.message_id, "assistant", value.text, value.session_id,
            value.created_at, value.in_reply_to, value.attachments)
        self._finish(record, ResultPayload("succeeded", value,
            effects={"message_stored": True, "client_received": False, "human_read": "unknown"}),
            commit=lambda: self.store._insert(message))

    def _failure_effects(self, record):
        return {"message_stored": False, "client_received": False, "human_read": "unknown"}

    def _domain_state(self):
        return {"backend": "bounded_conversation", **self.store.usage(),
                "client_received": sum(v.received_at is not None for v in self.store.messages)}
