"""Deterministic, source-preserving UTF-8 context budgeting."""

from __future__ import annotations

from copy import deepcopy
from collections import deque
from dataclasses import fields, is_dataclass
from datetime import datetime
import json
from collections.abc import Mapping

from m_agent.contracts.subject import CommandResult, ModelContext, SubjectRunInput
from m_agent.contracts.workspace import WorkspaceError


def _data(value: object) -> object:
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: _data(getattr(value, field.name)) for field in fields(value)
                if field.name != "lease"}
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(key): _data(item) for key, item in value.items() if key != "lease"}
    if isinstance(value, (tuple, list)):
        return [_data(item) for item in value]
    if value is None or type(value) in (str, int, float, bool):
        return value
    raise WorkspaceError("context_schema", f"unsupported context value: {type(value).__name__}")


def _encode(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def _identity(value: object) -> object:
    """Retain source/time/status metadata before allocating space for prose."""
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if (key.endswith(("_id", "_ids", "_ref", "_refs", "_at", "_version"))
                    or key in {"kind", "version", "status", "knowledge", "observed_only",
                               "processed", "availability", "stage", "capability", "omitted",
                               "originating_run", "assigned_run", "method", "code", "error",
                               "receipt_state", "source_acked", "stale", "state", "expected_versions"}):
                result[key] = deepcopy(item)
            elif isinstance(item, (dict, list)):
                nested = _identity(item)
                if nested:
                    result[key] = nested
        return result
    if isinstance(value, list):
        return [metadata for item in value if (metadata := _identity(item))]
    return None


def _compact_exchange(exchange):
    """An omitted body still carries identity/version facts, never invented state."""
    result = {key: deepcopy(value) for key, value in exchange.items()
              if key not in ("arguments", "value")}
    result.update(arguments=_identity(exchange.get("arguments")),
                  value=_identity(exchange.get("value")), omitted=True)
    # Small returns such as checkpoint version pairs are important and their
    # primitive array shape has no field name for _identity to recognize.
    if len(_encode(exchange.get("value")).encode("utf-8")) <= 1024:
        result["value"] = deepcopy(exchange.get("value"))
    return result


class ServiceHistory:
    """Run-local bounded receipts for real service calls, not model chat memory."""

    def __init__(self, *, max_records=32, max_bytes=32768):
        if type(max_records) is not int or not 1 <= max_records <= 32:
            raise ValueError("service history record limit must be in 1..32")
        if type(max_bytes) is not int or not 1 <= max_bytes <= 32768:
            raise ValueError("service history byte limit must be in 1..32768")
        self.max_records = max_records
        self.max_bytes = max_bytes
        self._items = deque()
        self._bytes = 2
        self.omitted_records = 0

    @property
    def items(self):
        return tuple(deepcopy(item) for item, _ in self._items)

    @property
    def encoded_bytes(self):
        return self._bytes

    def append(self, step: int, arguments: dict, result: CommandResult):
        exchange = {"step": step, "arguments": _data(arguments), **_data(result)}
        cost = len(_encode(exchange).encode("utf-8")) + 1
        if cost + 2 > self.max_bytes:
            exchange = _compact_exchange(exchange)
            cost = len(_encode(exchange).encode("utf-8")) + 1
        while self._items and (len(self._items) >= self.max_records or self._bytes + cost > self.max_bytes):
            _, old_cost = self._items.popleft()
            self._bytes -= old_cost
            self.omitted_records += 1
        if self._bytes + cost <= self.max_bytes:
            self._items.append((exchange, cost))
            self._bytes += cost
        else:
            self.omitted_records += 1


class ContextBuilder:
    """Build the entire model input; omitted objects remain in the workspace.

    Stable view order is retained. Bodies are filled in priority order (assigned
    evidence, pending actions, affairs, other records), after identity metadata.
    Every omission has a count or explicit flag, and the original view cursor is
    kept so a subject can request the missing records through services.
    """

    def build(self, input: SubjectRunInput,
              feedback: tuple[CommandResult, ...] = (), *, step: int = 0,
              history: ServiceHistory | None = None) -> ModelContext:
        limit = input.budget.max_context_bytes
        workspace = _data(input.workspace_view)
        if not isinstance(workspace, dict):
            raise WorkspaceError("context_schema", "workspace view must be a record")
        all_items = workspace.get("items", [])
        if not isinstance(all_items, list):
            raise WorkspaceError("context_schema", "workspace items must be a sequence")
        meta = {key: value for key, value in workspace.items() if key != "items"}
        meta.update(items=[], context_omitted_records=0)
        document = {
            "schema": "subject-context-v0",
            "run": {"run_id": input.run_id, "trigger": _data(input.trigger),
                    "assigned_entry_ids": list(input.assigned_entries), "step": step},
            "budget": _data(input.budget),
            "capabilities": [], "workspace": meta, "pss": None, "feedback": [],
            "service_history": {"items": [], "omitted_records": 0},
            "omissions": {"capabilities": 0, "pss": False, "feedback": 0, "service_history": 0},
        }

        def fits() -> bool:
            return len(_encode(document).encode("utf-8")) <= limit

        # Reserve enough digits/flags for omission metadata up front.
        document["omissions"].update(capabilities=len(input.capabilities),
                                     pss=input.pss is not None, feedback=len(feedback))
        meta["context_omitted_records"] = len(all_items)
        history_items = history.items if history is not None else ()
        history_omitted = history.omitted_records if history is not None else 0
        document["service_history"]["omitted_records"] = history_omitted + len(history_items)
        document["omissions"]["service_history"] = history_omitted + len(history_items)
        if not fits():
            raise WorkspaceError("context_budget", "run identity and omission metadata exceed context budget")

        # Latest tool feedback is important for safely reusing a prepared action.
        for result in feedback:
            full = _data(result)
            document["feedback"].append(full)
            document["omissions"]["feedback"] -= 1
            if not fits():
                document["feedback"][-1] = {"method": result.method, "status": result.status,
                    "code": result.code, "value": _identity(full.get("value")), "omitted": True}
                if not fits():
                    document["feedback"].pop()
                    document["omissions"]["feedback"] += 1

        # Keep recent service identities across steps without replacing the
        # latest-batch feedback contract or crowding out assigned source bodies.
        history_ceiling = len(_encode(document).encode("utf-8")) + min(8192, limit // 3)
        visible_history = document["service_history"]["items"]
        for exchange in reversed(history_items):
            visible_history.insert(0, exchange)
            document["service_history"]["omitted_records"] -= 1
            document["omissions"]["service_history"] -= 1
            if len(_encode(document).encode("utf-8")) > min(limit, history_ceiling):
                visible_history[0] = _compact_exchange(exchange)
                if len(_encode(document).encode("utf-8")) > min(limit, history_ceiling):
                    visible_history.pop(0)
                    document["service_history"]["omitted_records"] += 1
                    document["omissions"]["service_history"] += 1

        for capability in input.capabilities:
            document["capabilities"].append(_data(capability))
            document["omissions"]["capabilities"] -= 1
            if not fits():
                document["capabilities"].pop()
                document["omissions"]["capabilities"] += 1

        # PSS provenance and availability also precede prose; sampling may have
        # observed a report which reliable ingress has not accepted yet.
        pss = _data(input.pss) if input.pss is not None else None
        if pss is not None:
            document["pss"] = _identity(pss)
            if (len(_encode(document["pss"]).encode("utf-8")) > min(4096, limit // 5)
                    or not fits()):
                document["pss"] = None

        # First keep references and source metadata for as much of the view as
        # possible, before allowing a single long text to consume the window.
        assigned = set(input.assigned_entries)
        def priority(pair: tuple[int, dict]) -> tuple[int, int]:
            index, item = pair
            return (0 if item.get("record_id") in assigned else
                    {"actions": 1, "affairs": 2, "inbox": 3, "activities": 4}.get(item.get("kind"), 5), index)

        # The candidate identity set is itself bounded. A large cache of old
        # reports must not consume the entire window before current evidence can
        # be read. Remaining candidates are represented by count/view cursor.
        initial_bytes = len(_encode(document).encode("utf-8"))
        identity_ceiling = initial_bytes + (limit - initial_bytes) // 2
        included: list[tuple[int, dict, dict]] = []
        for index, original in sorted(enumerate(all_items), key=priority):
            skeleton = dict(original)
            skeleton["value"] = _identity(original.get("value"))
            skeleton["omitted"] = True
            meta["items"].append(skeleton)
            meta["context_omitted_records"] -= 1
            if len(_encode(document).encode("utf-8")) <= identity_ceiling:
                included.append((index, original, skeleton))
            else:
                # The reference alone is still useful for a by-id read.
                skeleton["value"] = None
                if len(_encode(document).encode("utf-8")) <= identity_ceiling:
                    included.append((index, original, skeleton))
                else:
                    meta["items"].pop()
                    meta["context_omitted_records"] += 1

        included.sort(key=lambda item: item[0])
        meta["items"] = [skeleton for _, _, skeleton in included]
        positions = {source_index: position for position, (source_index, _, _) in enumerate(included)}
        for source_index, original in sorted(((index, original) for index, original, _ in included), key=priority):
            position = positions[source_index]
            old = meta["items"][position]
            meta["items"][position] = original
            if not fits():
                meta["items"][position] = old

        if input.pss is not None:
            old_pss = document["pss"]
            document["pss"] = pss
            document["omissions"]["pss"] = False
            if not fits():
                document["pss"] = old_pss
                document["omissions"]["pss"] = True

        text = _encode(document)
        truncated = (bool(workspace.get("truncated")) or bool(meta["context_omitted_records"])
                     or any(item.get("omitted") for item in meta["items"])
                     or any(document["omissions"].values())
                     or any(item.get("omitted") for item in document["feedback"])
                     or any(item.get("omitted") for item in visible_history))
        return ModelContext(input.run_id, text, len(text.encode("utf-8")), truncated)
