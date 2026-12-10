"""A passive registry: validates instances, but never starts or schedules them."""

from __future__ import annotations

import inspect
from dataclasses import dataclass

from .contracts.data import (CapabilityDescriptor, Category, ProtocolError,
                             Registered, Rejected, SubsystemDescriptor)
from .contracts.interfaces import Subsystem
from .contracts.validation import SchemaCatalog, builtin_schemas, identifier, validate


@dataclass(frozen=True)
class CapabilityBinding:
    instance: Subsystem
    capability: CapabilityDescriptor


class SubsystemRegistry:
    def __init__(self, schemas: SchemaCatalog | None = None) -> None:
        self.schemas = schemas if schemas is not None else builtin_schemas()
        self._instances: dict[str, Subsystem] = {}
        self._descriptors: dict[str, SubsystemDescriptor] = {}

    def register_perception(self, instance: Subsystem) -> Registered | Rejected:
        return self._register(instance, "perception")

    def register_execution(self, instance: Subsystem) -> Registered | Rejected:
        return self._register(instance, "execution")

    def register_memory(self, instance: Subsystem) -> Registered | Rejected:
        return self._register(instance, "memory")

    def _register(self, instance: Subsystem, category: Category) -> Registered | Rejected:
        def reject(code: str, message: str) -> Rejected:
            return Rejected(ProtocolError(code, message))

        try:
            descriptor = instance.descriptor
            validate(descriptor, SubsystemDescriptor)
            identifier(descriptor.subsystem_id)
            identifier(descriptor.instance_id)
        except (AttributeError, ValueError, TypeError) as exc:
            return reject("invalid_descriptor", str(exc))
        if descriptor.subsystem_id in self._instances:
            return reject("duplicate_subsystem_id", descriptor.subsystem_id)
        if descriptor.category != category:
            return reject("category_mismatch", f"Expected {category}")
        if descriptor.protocol_version != "0":
            return reject("incompatible_protocol", descriptor.protocol_version)
        try:
            self._check(instance, descriptor)
        except (ValueError, TypeError) as exc:
            return reject("invalid_descriptor", str(exc))
        self._instances[descriptor.subsystem_id] = instance
        self._descriptors[descriptor.subsystem_id] = descriptor
        return Registered(descriptor)

    def _check(self, instance: Subsystem, descriptor: SubsystemDescriptor) -> None:
        # Bound method arity and async/sync shape are checked without calling it.
        requirements = {"start": (True, 1), "stop": (True, 1),
                        "sample": (False, 1), "ack_reports": (False, 1),
                        "get_request": (False, 1)}
        allowed = {"perception": {"accept"}, "execution": {"call", "submit"},
                   "memory": {"ingest", "retrieve"}}
        modes = {"accept": "receipt", "call": "direct", "submit": "background",
                 "ingest": "direct", "retrieve": "direct"}
        names: set[str] = set()
        if not descriptor.capabilities:
            raise ValueError("At least one capability is required")
        for cap in descriptor.capabilities:
            identifier(cap.name)
            if cap.name in names or not cap.description.strip():
                raise ValueError("Capabilities need unique names and descriptions")
            names.add(cap.name)
            if cap.entrypoint not in allowed[descriptor.category] or cap.call_mode != modes[cap.entrypoint]:
                raise ValueError("Capability category, entrypoint and mode disagree")
            self.schemas.resolve(cap.input_schema)
            self.schemas.resolve(cap.output_schema)
            if cap.call_mode == "direct":
                if type(cap.default_wait_ms) is not int or type(cap.max_wait_ms) is not int or not 0 < cap.default_wait_ms <= cap.max_wait_ms:
                    raise ValueError("Direct capabilities need valid wait budgets")
            elif cap.default_wait_ms is not None or cap.max_wait_ms is not None:
                raise ValueError("Only direct capabilities have wait budgets")
            if cap.supports_cancel and cap.call_mode != "background":
                raise ValueError("Only background capabilities support cancellation")
            requirements[cap.entrypoint] = (cap.call_mode == "direct", 2 if cap.call_mode == "direct" else 1)
            if cap.call_mode == "background":
                requirements["get_operation"] = (False, 1)
            if cap.supports_cancel:
                requirements["cancel"] = (False, 1)
        if descriptor.category == "memory" and not {"ingest", "retrieve"}.issubset({cap.entrypoint for cap in descriptor.capabilities}):
            raise ValueError("Memory v0 requires ingest and retrieve")
        for name, (is_async, arity) in requirements.items():
            method = getattr(instance, name, None)
            if not callable(method) or inspect.iscoroutinefunction(method) != is_async:
                raise ValueError(f"Missing or incompatible method: {name}")
            signature = inspect.signature(method)
            signature.bind(*([None] * arity))
            if arity == 2:
                signature.bind(None)  # Waiting options must be optional.

    def get(self, subsystem_id: str) -> Subsystem:
        """Raise KeyError for an unregistered identity; perform no lifecycle work."""
        return self._instances[subsystem_id]

    def list_descriptors(self, category: Category | None = None) -> tuple[SubsystemDescriptor, ...]:
        if category is not None and category not in ("perception", "execution", "memory"):
            raise ValueError("Unknown subsystem category")
        return tuple(item for item in self._descriptors.values()
                     if category is None or item.category == category)

    def resolve(self, subsystem_id: str, capability_name: str) -> CapabilityBinding:
        instance = self.get(subsystem_id)
        for capability in self._descriptors[subsystem_id].capabilities:
            if capability.name == capability_name:
                return CapabilityBinding(instance, capability)
        raise KeyError(capability_name)
