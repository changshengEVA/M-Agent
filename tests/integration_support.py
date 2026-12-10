"""Deterministic external/fault boundaries for integrated v0 acceptance.

These fixtures never write control/workspace success states. They gate the actual
subsystem worker, adapter, or receipt/ack boundary and expose device evidence.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from collections.abc import Mapping
from dataclasses import dataclass, fields, is_dataclass
from datetime import datetime
from uuid import uuid4
from weakref import WeakSet

from m_agent.adapters.speech import SpeechCompletion
from m_agent.contracts.data import ProtocolError, SpeechProgress
from m_agent.subsystems.execution.time_query import TimeQuerySubsystem
from m_agent.subsystems.memory.simple_rag import SimpleRagSubsystem
from m_agent.subsystems.perception.user_text import UserTextSubsystem


class Barrier:
    instances = WeakSet()

    def __init__(self, open=False):
        self.instances.add(self)
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.arrivals = 0
        if open:
            self.release.set()

    async def wait(self):
        self.arrivals += 1
        self.entered.set()
        await self.release.wait()

    def open(self):
        self.release.set()

    def close(self):
        self.release.clear()
        self.entered.clear()


async def turns(count=30):
    """Give due cooperative tasks a finite number of opportunities; no idle wait."""
    for _ in range(count):
        await asyncio.sleep(0)


async def advance(center, clock, seconds=.1, turns_per_tick=30):
    clock.advance(seconds)
    await center.tick()
    await turns(turns_per_tick)


async def reach(center, clock, predicate, *, limit=100, seconds=.1):
    for _ in range(limit):
        if predicate():
            return
        await advance(center, clock, seconds)
    if not predicate():
        raise AssertionError(f"Condition not reached in {limit} bounded ticks; status={center.get_status()!r}")


class GatedMemory(SimpleRagSubsystem):
    """Gate immediately before real index publication or retrieval snapshot."""
    def __init__(self, subsystem_id="memory.E", *, ingest_open=True, retrieve_open=False):
        super().__init__(subsystem_id)
        self.ingest_barrier = Barrier(ingest_open)
        self.retrieve_barrier = Barrier(retrieve_open)
        self.ingested = []
        self.retrieved = []

    async def _ingest(self, record):
        await self.ingest_barrier.wait()
        await super()._ingest(record)
        self.ingested.append(record.ref)

    async def _retrieve(self, record):
        await self.retrieve_barrier.wait()
        await super()._retrieve(record)
        self.retrieved.append(record.ref)

    def release_all(self):
        self.ingest_barrier.open()
        self.retrieve_barrier.open()


class GatedTime(TimeQuerySubsystem):
    def __init__(self, subsystem_id="execution.time"):
        super().__init__(subsystem_id)
        self.barrier = Barrier()
        self.executions = 0

    async def _execute(self, record):
        self.executions += 1
        await self.barrier.wait()
        await super()._execute(record)


class LostAckText(UserTextSubsystem):
    """The source applies one ack; only its reply is lost at the protocol boundary."""
    def __init__(self, subsystem_id="perception.text"):
        super().__init__(subsystem_id)
        self.lose_next_ack = False
        self.lose_ack_for = None
        self.lost_refs = []
        self.ack_attempts = []
        self.ack_times = []
        self.ack_replies = []

    def ack_reports(self, report_refs):
        self.ack_attempts.append(tuple(report_refs))
        self.ack_times.append(self._clock.monotonic())
        reply = super().ack_reports(report_refs)
        self.ack_replies.append(reply)
        if self.lose_next_ack and (self.lose_ack_for is None or self.lose_ack_for in report_refs):
            self.lose_next_ack = False
            self.lost_refs.append(tuple(report_refs))
            raise ConnectionError("Injected: acknowledgement applied, reply lost")
        return reply


@dataclass
class Playback:
    operation_ref: object
    text: str
    stop: asyncio.Event
    progress: object
    barrier: Barrier
    completion: SpeechCompletion | None = None
    result: SpeechCompletion | None = None


class ControlledSpeechAdapter:
    """No audio. Actual starts, cancellation signals and reconciliation are explicit."""
    def __init__(self, clock):
        self.clock = clock
        self.device_id = "acceptance-speaker-" + uuid4().hex
        self.opened = False
        self.playbacks = []
        self.reconcile_attempts = []

    async def open(self):
        self.opened = True

    async def close(self):
        self.opened = False

    async def speak(self, operation_ref, text, stop, progress):
        if not self.opened:
            raise RuntimeError("Device is closed")
        playback = Playback(operation_ref, text, stop, progress, Barrier())
        self.playbacks.append(playback)
        progress(SpeechProgress("playing", self.clock.now(), 0, 10000))
        await playback.barrier.wait()
        if playback.completion is None:
            raise ConnectionError("Injected: device state temporarily unavailable")
        return playback.completion

    async def reconcile(self, operation_ref):
        self.reconcile_attempts.append((self.clock.monotonic(), operation_ref))
        return self.find(operation_ref).result

    def find(self, operation_ref=None):
        if operation_ref is None:
            return self.playbacks[-1]
        return next(playback for playback in self.playbacks if playback.operation_ref == operation_ref)

    @property
    def starts(self):
        return len(self.playbacks)

    def progress(self, milliseconds, operation_ref=None):
        self.find(operation_ref).progress(SpeechProgress("playing", self.clock.now(), milliseconds, 10000))

    def unknown(self, operation_ref=None):
        self.find(operation_ref).barrier.open()

    def finish(self, outcome="succeeded", operation_ref=None):
        playback = self.find(operation_ref)
        complete = outcome == "succeeded"
        result = SpeechCompletion(outcome, True, complete, True,
                                  10000 if complete else 100, 10000,
                                  ProtocolError("device_failed", "Controlled external failure") if outcome == "failed" else None)
        playback.completion = result
        playback.result = result
        playback.barrier.open()

    def release_all(self):
        for playback in self.playbacks:
            if playback.result is None:
                self.finish("cancelled" if playback.stop.is_set() else "succeeded", playback.operation_ref)

class ScenarioAdapter:
    """Scripted proposals replace model decisions only; context and services stay real."""
    def __init__(self, callback):
        self.callback = callback
        self.contexts = []
        self.calls_by_run = {}

    async def propose(self, context, output_schema, budget):
        self.contexts.append(context)
        step = self.calls_by_run.get(context.run_id, 0)
        self.calls_by_run[context.run_id] = step + 1
        result = self.callback(context, step)
        if hasattr(result, "__await__"):
            result = await result
        return result


def context_items(context, kind):
    """Read actual serialized workspace records from a fresh model context."""
    view = context.data.get("workspace", {})
    if not isinstance(view, dict):
        return []
    return [item["value"] for item in view.get("items", [])
            if item.get("kind") == kind and item.get("value") is not None]


def assigned(context):
    return tuple(context.data.get("run", {}).get("assigned_entry_ids", ()))


def absorb(context, step):
    from m_agent.contracts.subject import Proposal, SubjectRunResult
    return Proposal(result=SubjectRunResult(processed_entry_ids=assigned(context)))


class RejectingIngressMixin:
    """Storage fault wrapping only the documented atomic receive boundary."""
    reject_receipts = False
    receipt_attempts = None

    def release_all(self):
        self.reject_receipts = False

    def receive_report(self, report, received_at, *args, **kwargs):
        from m_agent.contracts.workspace import WorkspaceError
        if self.receipt_attempts is None:
            self.receipt_attempts = []
        self.receipt_attempts.append(report.ref)
        if self.reject_receipts and report.kind == "input.received":
            raise WorkspaceError("injected_receipt_failure", "Storage write barrier is closed")
        entry = super().receive_report(report, received_at, *args, **kwargs)
        if report.kind == "input.received":
            if not hasattr(self, "receipt_boundary_snapshots"):
                self.receipt_boundary_snapshots = []
            flows = [flow for flow in self.flows.values() if flow.source_ref == report.ref]
            self.receipt_boundary_snapshots.append({"source_ref": report.ref,
                "flow_requests": tuple(flow.request_ref for flow in flows),
                "reserved": tuple(flow.request_ref in self.reservations for flow in flows)})
        return entry

class IntegratedHarness:
    """Unittest mixin assembling real registered subsystem/control/subject instances."""
    async def asyncSetUp(self):
        self.environments = []

    async def new_center(self, *, modules=None, runner=None, config=None, workspace=None,
                         clock=None, speech=None):
        from datetime import datetime, timezone
        from m_agent.clock import ManualClock
        from m_agent.contracts.control import CenterConfig
        from m_agent.contracts.data import Registered
        from m_agent.contracts.interfaces import HostContext
        from m_agent.control.center import ControlCenter
        from m_agent.registry import SubsystemRegistry
        from m_agent.subsystems.execution.speech import SpeechSubsystem
        clock = clock or ManualClock(start=datetime(2030, 1, 1, tzinfo=timezone.utc))
        speech = speech or ControlledSpeechAdapter(clock)
        if runner is not None:
            runner.clock = clock
        modules = modules or [UserTextSubsystem(), TimeQuerySubsystem(), SpeechSubsystem(), SimpleRagSubsystem()]
        registry = SubsystemRegistry()
        for module in modules:
            reply = getattr(registry, "register_" + module.descriptor.category)(module)
            self.assertIsInstance(reply, Registered, reply)
        contexts = {module.descriptor.subsystem_id: HostContext(clock=clock, adapters={"speech": speech})
                    for module in modules}
        center = ControlCenter(registry, contexts, workspace=workspace, runner=runner,
                               clock=clock, config=config or CenterConfig(auto_pump=False))
        self.environments.append((center, clock, speech, modules))
        result = await center.start()
        self.assertEqual(result.phase, "running", result)
        self.center, self.clock, self.speech = center, clock, speech
        return center, clock, speech

    def submit(self, text, input_id="input-1", subsystem_id="perception.user_text"):
        from m_agent.contracts.data import Accepted, InputSource, UserTextInput
        reply = self.center.gateway.accept_text(subsystem_id,
                    UserTextInput(input_id, text, InputSource("acceptance", "scenario")))
        self.assertIsInstance(reply.subsystem_reply, Accepted, reply)
        return reply

    async def asyncTearDown(self):
        from m_agent.contracts.data import StopOptions
        evidence_root = os.environ.get("M_AGENT_VALIDATION_EVIDENCE")
        evidence = self.capture_evidence() if evidence_root else None
        try:
            for barrier in tuple(Barrier.instances):
                barrier.open()
            for center, clock, speech, modules in reversed(self.environments):
                release_storage = getattr(center.workspace, "release_all", None)
                if release_storage is not None:
                    release_storage()
                for module in modules:
                    release = getattr(module, "release_all", None)
                    if release is not None:
                        release()
                speech.release_all()
                task = asyncio.create_task(center.stop(StopOptions(5000, "cancel")))
                for _ in range(100):
                    if task.done():
                        break
                    speech.release_all()
                    await advance(center, clock, .1)
                if not task.done():
                    task.cancel()
                    raise AssertionError("Teardown could not finish the owned control shutdown")
                result = task.result()
                self.assertEqual(result.phase, "stopped", result)
        finally:
            if evidence_root:
                directory = Path(evidence_root)
                directory.mkdir(parents=True, exist_ok=True)
                evidence["after_shutdown"] = self.capture_evidence()["environments"]
                (directory / (self.id().split(".")[-1] + ".json")).write_text(
                    json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")

    def capture_evidence(self):
        def data(value):
            if is_dataclass(value):
                return {field.name: data(getattr(value, field.name)) for field in fields(value)}
            if isinstance(value, datetime):
                return value.isoformat()
            if isinstance(value, Mapping):
                return {str(key): data(item) for key, item in value.items()}
            if isinstance(value, (tuple, list)):
                return [data(item) for item in value]
            if value is None or isinstance(value, (str, int, float, bool)):
                return value
            return repr(value)
        environments = []
        for center, clock, speech, modules in self.environments:
            workspace = {name: data(getattr(center.workspace, name)) for name in
                ("inbox", "requests", "flows", "reservations", "affairs", "activities",
                 "actions", "contexts", "evidence_links", "runs", "continuations", "commands")}
            environments.append({"config": data(center.config), "clock_utc": data(clock.now()),
                "clock_monotonic": clock.monotonic(), "clock_origin_utc": data(clock.start), "status": center.get_status(),
                "descriptors": data(tuple(module.descriptor for module in modules)),
                "frames": data(center.frames), "trace": data(center.trace),
                "workspace": workspace, "capacity": data(center.workspace.capacity_usage()),
                "receipt_boundary_snapshots": data(getattr(center.workspace, "receipt_boundary_snapshots", ())),
                "speech": {"starts": speech.starts,
                    "playbacks": [{"operation_ref": data(item.operation_ref), "text": item.text,
                                  "cancel_signalled": item.stop.is_set(), "completion": data(item.completion),
                                  "reconciled_result": data(item.result)} for item in speech.playbacks],
                    "reconcile_attempts": data(speech.reconcile_attempts)}})
        return {"scenario": self.id(), "validation_run_id": os.environ.get("M_AGENT_VALIDATION_RUN_ID"),
                "environments": environments}



