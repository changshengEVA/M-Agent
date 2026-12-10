"""Single-hop category expansion and deterministic text conversions."""
from __future__ import annotations

import hashlib
from ..contracts.control import FlowBinding, MemoryActivationView
from ..contracts.data import (InputReceived, MemoryMaterial, MemoryWriteArguments,
    RequestRef, RetrievalArguments, RetrievalValue, SourceRef)
from ..contracts.workspace import FlowDelivery, RequestIntent, WorkspaceError
from ..contracts.validation import encode


def stable_id(namespace, *parts):
    return namespace + '-' + hashlib.sha256(encode(parts)).hexdigest()[:40]


def material_id(ref):
    return stable_id('material', 'text-v1', ref)


def expand(registry, descriptors, rules):
    bindings = []
    identities = set()
    for rule in rules:
        if rule.rule_id in identities or not rule.rule_id or rule.version < 1:
            raise WorkspaceError('invalid_rule', 'Duplicate rule identity or version')
        identities.add(rule.rule_id)
        if (rule.source_category, rule.target_category, rule.trigger, rule.transform) != (
                'perception', 'memory', 'input.received', 'text-v1'):
            raise WorkspaceError('invalid_rule', 'v0 supports single-hop text perception to memory')
        if rule.target_action not in ('ingest', 'retrieve'):
            raise WorkspaceError('invalid_rule', 'Unsupported target action')
        explicit = dict(rule.bindings)
        if len(explicit) != len(rule.bindings):
            raise WorkspaceError('invalid_rule', 'Duplicate target binding')
        targets = tuple(d for d in descriptors if d.category == rule.target_category)
        if set(explicit) - {d.subsystem_id for d in targets}:
            raise WorkspaceError('invalid_rule', 'Binding names an unmanaged target')
        for target in targets:
            caps = tuple(c for c in target.capabilities if c.entrypoint == rule.target_action
                         and (target.subsystem_id not in explicit or c.name == explicit[target.subsystem_id]))
            if len(caps) != 1:
                raise WorkspaceError('invalid_binding', target.subsystem_id)
            cap = caps[0]
            expected = MemoryWriteArguments if rule.target_action == 'ingest' else RetrievalArguments
            if registry.schemas.resolve(cap.input_schema) is not expected:
                raise WorkspaceError('invalid_transform', target.subsystem_id)
            for source in descriptors:
                if source.category == rule.source_category:
                    if not all(registry.schemas.resolve(c.output_schema) is InputReceived
                               for c in source.capabilities):
                        raise WorkspaceError('invalid_transform', source.subsystem_id)
                    bindings.append(FlowBinding(rule, source.subsystem_id, target.subsystem_id,
                                                target.instance_id, cap.name))
    return tuple(bindings)


def flows_for(report, bindings, chain_id):
    flows, intents = [], []
    if report.kind != 'input.received':
        return (), ()
    for binding in bindings:
        if binding.source_id != report.subsystem_id:
            continue
        rule = binding.rule
        source = report.payload.input.source
        text = report.payload.input.text
        if rule.target_action == 'ingest':
            args = MemoryWriteArguments((MemoryMaterial(material_id(report.ref), text,
                SourceRef(stable_id('source', source), locator=stable_id('report', report.ref))),))
        else:
            query = text.strip().encode('utf-8')[:1024].decode('utf-8', errors='ignore')
            args = RetrievalArguments(query, top_k=5)
        flow_id = stable_id('flow', rule.rule_id, rule.version, report.ref,
                            binding.target_id, binding.target_instance, binding.capability)
        ref = RequestRef(binding.target_id, binding.target_instance, stable_id('request', flow_id))
        flows.append(FlowDelivery(flow_id, rule.rule_id, str(rule.version), report.ref,
            binding.target_id, binding.target_instance, binding.capability, ref,
            action=rule.target_action, transform_version=rule.transform, arguments=args))
        intents.append(RequestIntent(ref, binding.capability, args, 'rule:' + rule.rule_id,
            source_ref=report.ref, flow_id=flow_id, chain_id=chain_id))
    return tuple(flows), tuple(intents)


def activation(report, flow, source):
    value = getattr(report.payload, 'value', None)
    if flow.action != 'retrieve' or not isinstance(value, RetrievalValue):
        return None
    candidates = tuple(item for item in value.items if item.material_id != material_id(flow.source_ref))
    text = source.payload.input.text.strip()
    return MemoryActivationView(stable_id('activation', flow.source_ref, report.ref, 1),
        flow.source_ref, flow.target_subsystem_id, report.ref, candidates,
        value.index_version, len(value.items) - len(candidates), len(text.encode('utf-8')) > 1024,
        value.truncated)
