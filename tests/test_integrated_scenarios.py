"""S1, S3-S7 and S9: deterministic end-to-end mechanism acceptance.

Every mutation goes through the host gateway or a real subject proposal/service.
Only external adapters and documented failure boundaries are controlled here.
"""
import asyncio
from dataclasses import replace
import unittest

from m_agent.contracts.control import AttentionPatch, AttentionRule, CenterConfig
from m_agent.contracts.data import (Accepted, CapabilityRequest, Completed, InputSource,
    MemoryMaterial, MemoryWriteArguments, OperationRef, Pending, Rejected, ReportRef,
    RequestRef, SourceRef, SpeechArguments, StopOptions, TimeArguments, UserTextInput,
    WaitOptions)
from m_agent.contracts.subject import Command, Proposal, SubjectRunResult, ReasoningFailure
from m_agent.contracts.workspace import (ActionDraft, ActionRef, ActivityRecord,
    AffairWrite, ContinuationCondition, ContinuationSpec, WorkspaceError, WorkspaceLimits,
    WorkspacePatch)
from m_agent.subject.runner import SubjectRunner
from m_agent.subsystems.execution.speech import SpeechSubsystem
from m_agent.subsystems.execution.time_query import TimeQuerySubsystem
from m_agent.subsystems.memory.simple_rag import SimpleRagSubsystem
from m_agent.subsystems.perception.user_text import UserTextSubsystem
from m_agent.workspace.store import WorkspaceStore
from integration_support import (Barrier, ControlledSpeechAdapter, GatedMemory, GatedTime,
    IntegratedHarness, LostAckText, RejectingIngressMixin, ScenarioAdapter, absorb, advance,
    assigned, context_items, reach, turns)


class RecordingRunner(SubjectRunner):
    def __init__(self, adapter):
        super().__init__(adapter)
        self.inputs = []
        self.services = []

    async def run(self, input, services):
        self.inputs.append(input)
        self.services.append(services)
        return await super().run(input, services)


class RejectingWorkspace(RejectingIngressMixin, WorkspaceStore):
    pass


class LostSpeechReceipt(SpeechSubsystem):
    def __init__(self):
        super().__init__()
        self.lose_once = True
        self.accepted_receipts = []

    def submit(self, request):
        reply = super().submit(request)
        if isinstance(reply, Accepted):
            self.accepted_receipts.append(reply.receipt)
            if self.lose_once:
                self.lose_once = False
                raise ConnectionError("Injected: speech accepted; receipt connection lost")
        return reply


class IntegratedScenarios(IntegratedHarness, unittest.IsolatedAsyncioTestCase):
    async def host_call(self, subsystem, request):
        task = asyncio.create_task(self.center.gateway.invoke(subsystem, request, WaitOptions(5000)))
        await reach(self.center, self.clock, task.done)
        return task.result()

    def reports(self, kind=None):
        return [entry for entry in self.center.workspace.inbox.values()
                if entry.report is not None and (kind is None or entry.report.kind == kind)]

    async def seed(self, targets):
        materials = tuple(MemoryMaterial("history-" + str(i), text,
                          SourceRef("historical-H" + str(i), "history")) for i, text in enumerate((
                          "周五会议在二楼，历史标记 H1", "报销截止周三，历史标记 H2", "出行优先高铁，历史标记 H3"), 1))
        for target in targets:
            reply = await self.host_call(target, CapabilityRequest("seed-" + target, "rag.ingest",
                                                                         MemoryWriteArguments(materials)))
            self.assertIsInstance(reply.subsystem_reply, Completed, reply)
        await reach(self.center, self.clock, lambda: all(entry.acked for entry in self.reports()))

    async def s1(self, *, subject=False, order="partial", expansion=False, empty=False, same_text=False):
        sources = [UserTextSubsystem("perception." + name) for name in ("A", "B", "C") + (("F",) if expansion else ())]
        slow = GatedMemory("memory.E")
        memories = [SimpleRagSubsystem("memory.D"), slow]
        if expansion:
            memories.append(SimpleRagSubsystem("memory.G"))
        runner = RecordingRunner(ScenarioAdapter(absorb)) if subject else None
        await self.new_center(modules=sources + [TimeQuerySubsystem(), SpeechSubsystem()] + memories, runner=runner)
        await self.seed([module.descriptor.subsystem_id for module in memories])
        baseline_runs = len(self.center.workspace.runs)
        baseline_flows = set(self.center.workspace.flows)
        if order == "retrieve_first":
            slow.ingest_barrier.close()
            slow.retrieve_barrier.open()
        texts = ["周五会议在哪", "报销何时截止", "出行方式", "周五会议"]
        if empty:
            texts = ["zzzzzz_no_match_" + str(i) for i in range(4)]
        if same_text:
            texts = ["会议共同文本"] * 4
        inputs = [self.submit(texts[i], "source-" + str(i), module.descriptor.subsystem_id)
                  for i, module in enumerate(sources)]
        expected = len(sources) * len(memories) * 2
        await reach(self.center, self.clock, lambda: len(set(self.center.workspace.flows) - baseline_flows) == expected)
        flows = list(self.center.workspace.flows.values())
        self.assertEqual(len({flow.request_ref for flow in flows}), expected)
        self.assertEqual({flow.action for flow in flows}, {"ingest", "retrieve"})
        self.assertEqual(len({flow.source_ref for flow in flows}), len(sources))
        self.assertTrue(all(flow.rule_version for flow in flows))
        self.assertEqual({(flow.source_ref.subsystem_id, flow.target_subsystem_id, flow.action) for flow in flows},
            {(source.descriptor.subsystem_id, memory.descriptor.subsystem_id, action)
             for source in sources for memory in memories for action in ("ingest", "retrieve")})
        if order == "retrieve_first":
            await reach(self.center, self.clock, lambda: len(slow.retrieved) == len(sources))
            self.assertEqual(len(slow.ingested), 1)  # Only preparation material was published.
            slow.ingest_barrier.open()
        else:
            await reach(self.center, self.clock, lambda: all(flow.status == "succeeded"
                        for flow in self.center.workspace.flows.values() if flow.target_subsystem_id != "memory.E"))
            await reach(self.center, self.clock, lambda: len(slow.ingested) == len(sources) + 1)
            old_frames = tuple(self.center.frames)
            old_frame_repr = repr(old_frames)
            sample_ids = []
            for _ in range(10):
                await advance(self.center, self.clock)
                frame = self.center.get_latest_pss()
                sample_ids.append(frame.frame_id)
                self.assertTrue(any(flow.target_subsystem_id == "memory.E" and flow.action == "retrieve"
                                    and flow.status != "succeeded" for flow in frame.flow_observations))
                if not empty:
                    self.assertTrue(frame.memory_items)
            self.assertEqual(len(set(sample_ids)), 10)
            if subject:
                self.assertGreater(len(self.center.workspace.runs), baseline_runs)
                self.assertTrue(any(run.status == "committed" for run in self.center.workspace.runs.values()))
                self.assertTrue(any(flow.status != "succeeded" for flow in self.center.workspace.flows.values()))
            else:
                self.assertEqual(len(self.center.workspace.runs), 0)
                self.assertTrue(all(not entry.processed for entry in self.reports("input.received")))
            runs_before_late = len(self.center.workspace.runs)
            slow.retrieve_barrier.open()
        await reach(self.center, self.clock, lambda: all(flow.status == "succeeded" for flow in self.center.workspace.flows.values()))
        if order != "retrieve_first":
            self.assertEqual(repr(old_frames), old_frame_repr)
        final_flows = tuple(self.center.workspace.flows.values())
        self.assertEqual(len(final_flows), expected)
        self.assertTrue(all(self.center.workspace.requests[flow.request_ref].dispatch_count == 1 for flow in final_flows))
        retrievals = [flow for flow in final_flows if flow.action == "retrieve"]
        self.assertEqual(len(retrievals), expected // 2)
        for flow in retrievals:
            self.assertIsNotNone(flow.result_ref)
            report = next(entry.report for entry in self.reports() if entry.source_ref == flow.result_ref)
            self.assertEqual(report.payload.outcome, "succeeded")
            ingest = next(item for item in final_flows if item.action == "ingest"
                          and item.source_ref == flow.source_ref and item.target_subsystem_id == flow.target_subsystem_id)
            own_materials = {item.material_id for item in ingest.arguments.materials}
            self.assertFalse(own_materials.intersection(item.material_id for item in flow.candidates))
            entry = self.center.workspace.entry_for_report(flow.result_ref)
            self.assertEqual(entry.projection.source_ref, flow.source_ref)
            self.assertEqual(entry.projection.result_ref, report.ref)
            self.assertTrue(entry.projection.candidate_limited)
            self.assertEqual(entry.projection.excluded_count,
                             sum(item.material_id in own_materials for item in report.payload.value.items))
            self.assertEqual(len(flow.candidates), len(report.payload.value.items) - entry.projection.excluded_count)
            if same_text and flow.target_subsystem_id == "memory.E":
                other_materials = {material.material_id for other in final_flows
                    if other.action == "ingest" and other.target_subsystem_id == "memory.E" and other.source_ref != flow.source_ref
                    for material in other.arguments.materials}
                self.assertTrue(own_materials.intersection(item.material_id for item in report.payload.value.items))
                self.assertTrue(other_materials.issubset({item.material_id for item in flow.candidates}))
            if empty:
                self.assertEqual(flow.candidates, ())
            elif order != "retrieve_first" and flow.target_subsystem_id == "memory.E":
                self.assertTrue(any(item.source.source_id.startswith("historical-") for item in flow.candidates) or same_text)
                if same_text:
                    self.assertTrue(any(item.source.source_id != "historical-H1" for item in flow.candidates))
        request_ids = tuple(self.center.workspace.requests)
        inbox_ids = tuple(self.center.workspace.inbox)
        for reply in inputs:
            self.center.gateway.get_request(reply.request_ref)
        await advance(self.center, self.clock)
        self.assertEqual(tuple(self.center.workspace.requests), request_ids)
        # Queries and sampling never create duplicate source-report identities.
        self.assertEqual(len(self.reports("input.received")), len(sources))
        self.assertEqual(len(set(self.center.workspace.flows)), expected)
        if subject:
            await reach(self.center, self.clock, lambda: all(entry.processed for entry in self.reports("input.received")))
            late_refs = {flow.result_ref for flow in retrievals if flow.target_subsystem_id == "memory.E" and flow.candidates}
            await reach(self.center, self.clock, lambda: all(self.center.workspace.entry_for_report(ref).processed for ref in late_refs))
            self.assertTrue(late_refs)
            self.assertGreater(len(self.center.workspace.runs), runs_before_late)

    async def test_S1_without_subject_partial_ten_frames(self):
        await self.s1()

    async def test_S1_subject_handles_partial_and_late_candidates(self):
        await self.s1(subject=True)

    async def test_S1_ingest_before_retrieve_and_identical_text_identity(self):
        await self.s1(order="ingest_first", same_text=True)

    async def test_S1_retrieve_before_ingest(self):
        await self.s1(order="retrieve_first")

    async def test_S1_empty_candidates_are_terminal_response(self):
        await self.s1(empty=True)

    async def test_S1_new_members_expand_to_twenty_four_flows(self):
        await self.s1(expansion=True)

    async def s3(self, boundary, *, abandon=False):
        blocked = Barrier()
        old_exited = asyncio.Event()
        cancellation_seen = asyncio.Event()
        first_run = []
        prepared = []

        async def script(context, step):
            if not first_run:
                first_run.append(context.run_id)
            if context.run_id == first_run[0]:
                if step == 0:
                    patch = WorkspacePatch(affairs=(AffairWrite("meeting", "说明会议", goal="说明完整"),),
                        activities=(ActivityRecord("explain", context.run_id, ("meeting",), assigned(context),
                                                   "按照输入准备会议说明", "speak"),))
                    return Proposal((Command("save_workspace", (patch,)),))
                if step == 1:
                    draft = ActionDraft("explain", "speech-original", "execution.speech", "speech.speak",
                        SpeechArguments("周五会议十五点"), ("meeting",), (("meeting", 1),), "用户要求口头说明", assigned(context))
                    prepared.append(draft)
                    return Proposal((Command("prepare_action", (draft,)),))
                if step == 2:
                    feedback = context.data["feedback"][-1]
                    self.assertEqual(feedback["status"], "ok", feedback)
                    action = ActionRef(feedback["value"]["action_id"])
                    if boundary != "A":
                        return Proposal((Command("invoke_action", (action, WaitOptions())),))
                if (boundary == "A" and step == 2) or (boundary != "A" and step == 3):
                    blocked.entered.set()
                    try:
                        await blocked.release.wait()
                    except asyncio.CancelledError:
                        cancellation_seen.set()
                        await blocked.release.wait()
                    old_exited.set()
                    return Proposal(result=SubjectRunResult(processed_entry_ids=assigned(context)))
            actions = context_items(context, "actions")
            self.assertTrue(actions, context.text)
            action = ActionRef(actions[0]["action_id"])
            if step == 0:
                commands = [Command("get_action", (action,))]
                if boundary == "A":
                    commands.append(Command("abandon_action", (action,), (("reason", "新运行决定沉默"),))
                                    if abandon else Command("invoke_action", (action, WaitOptions())))
                return Proposal(tuple(commands))
            if boundary != "A" and step == 1:
                request = context.data["feedback"][-1]["value"]["request"]
                self.assertIsNotNone(request["operation_ref"])
                return Proposal((Command("query_request", (RequestRef(**request["request_ref"]),)),
                                 Command("query_operation", (OperationRef(**request["operation_ref"]),))))
            return Proposal(result=SubjectRunResult(processed_entry_ids=assigned(context)))

        runner = RecordingRunner(ScenarioAdapter(script))
        speech_module = LostSpeechReceipt() if boundary == "B" else SpeechSubsystem()
        await self.new_center(modules=[UserTextSubsystem(), TimeQuerySubsystem(), speech_module, SimpleRagSubsystem()], runner=runner)
        source = self.submit("请口头说明会议安排")
        await reach(self.center, self.clock, blocked.entered.is_set)
        old_input, old_service = runner.inputs[0], runner.services[0]
        action_before = next(iter(self.center.workspace.actions.values()))
        original_request = action_before.request_ref
        intent_before = self.center.workspace.requests[original_request]
        self.assertTrue(self.center.workspace.runs[old_input.run_id].checkpoints)
        preparation = next(event for event in self.center.trace if event.event == "action_prepared" and action_before.action_id in event.refs)
        dispatches = [event for event in self.center.trace if event.event == "dispatch" and repr(original_request) in event.refs]
        if boundary == "A":
            self.assertEqual(dispatches, [])
        else:
            self.assertEqual(len(dispatches), 1)
            self.assertLess(preparation.sequence, dispatches[0].sequence)
        self.assertIn(original_request, self.center.workspace.reservations)
        self.assertEqual(self.speech.starts, 0 if boundary == "A" else 1)
        same = old_service.prepare_action(prepared[0])
        self.assertEqual(same.action_id, action_before.action_id)
        with self.assertRaises(WorkspaceError) as conflict:
            old_service.prepare_action(replace(prepared[0], arguments=SpeechArguments("不同固定参数")))
        self.assertEqual(conflict.exception.code, "identity_conflict")
        self.center.interrupt_subject("test_boundary_" + boundary)
        await reach(self.center, self.clock, cancellation_seen.is_set)
        with self.assertRaises(WorkspaceError):
            old_service.save_workspace(WorkspacePatch(affairs=(AffairWrite("illegal", "过期写入"),)))
        with self.assertRaises(WorkspaceError):
            old_service.prepare_action(replace(prepared[0], action_key="stale-new-call"))
        with self.assertRaises(WorkspaceError):
            await old_service.invoke_action(action_before.ref, WaitOptions())
        with self.assertRaises(WorkspaceError):
            self.center.workspace.commit_run(old_input.run_id, old_input.lease,
                    SubjectRunResult(processed_entry_ids=old_input.assigned_entries))
        frame_ids = []
        for _ in range(3):
            await advance(self.center, self.clock)
            frame_ids.append(self.center.get_latest_pss().frame_id)
        self.assertEqual(len(set(frame_ids)), 3)
        self.assertEqual(len(runner.inputs), 1)
        self.assertNotIn("illegal", self.center.workspace.affairs)
        self.assertFalse(next(entry for entry in self.reports("input.received")
                              if entry.report.request_id == source.request_ref.request_id).processed)
        blocked.open()
        await reach(self.center, self.clock, lambda: len(runner.inputs) >= 2)
        await reach(self.center, self.clock, lambda: all(entry.processed for entry in self.reports("input.received")))
        if boundary == "A" and abandon:
            self.assertEqual(self.speech.starts, 0)
            self.assertNotIn(original_request, self.center.workspace.reservations)
            self.assertEqual(self.center.workspace.actions[action_before.action_id].status, "abandoned")
        else:
            await reach(self.center, self.clock, lambda: self.speech.starts == 1)
            self.assertEqual(self.center.workspace.actions[action_before.action_id].request_ref, original_request)
            self.assertEqual(self.center.workspace.actions[action_before.action_id].originating_run, old_input.run_id)
            self.assertEqual(len([intent for intent in self.center.workspace.requests.values()
                                  if intent.capability == "speech.speak"]), 1)
            self.assertEqual(len({item.operation_ref for item in self.speech.playbacks}), 1)
            intent = self.center.workspace.requests[original_request]
            self.assertEqual(intent.dispatch_count, 1)
            self.assertEqual(intent.initiator, old_input.run_id)
            if boundary == "A":
                self.assertNotIn(old_input.run_id, intent.dispatch_authorizations)
            self.speech.finish()
            await reach(self.center, self.clock, lambda: self.center.workspace.requests[original_request].result_ref is not None)
        self.assertTrue(old_exited.is_set())

    async def test_S3_A_prepared_action_resumes_same_request(self):
        await self.s3("A")

    async def test_S3_A_prepared_action_abandon_releases_reservation(self):
        await self.s3("A", abandon=True)

    async def test_S3_B_accepted_receipt_lost_does_not_duplicate_playback(self):
        await self.s3("B")

    async def test_S3_C_receipt_before_commit_keeps_effects_and_reassigns_input(self):
        await self.s3("C")


    async def test_S5_cumulative_threshold_cache_reevaluation_and_sampling(self):
        phase = {"version": 1, "interval": 500, "delta": 1000, "command": "attention-initial"}
        applied = []
        def script(context, step):
            if step == 0 and phase["command"] not in applied:
                applied.append(phase["command"])
                patch = AttentionPatch((AttentionRule("execution.speech", min_interval_ms=phase["interval"],
                                                       min_progress_delta_ms=phase["delta"]),))
                return Proposal((Command("update_attention", (phase["command"], patch, phase["version"])),))
            return Proposal(result=SubjectRunResult(processed_entry_ids=assigned(context)))
        runner = RecordingRunner(ScenarioAdapter(script))
        await self.new_center(runner=runner)
        self.submit("请设置默认进度关注")
        await reach(self.center, self.clock, lambda: self.center.attention.config.version == 2)
        reply = await self.center.gateway.invoke("execution.speech",
                    CapabilityRequest("speech-progress", "speech.speak", SpeechArguments("持续播放")))
        self.assertIsInstance(reply.subsystem_reply, Accepted, reply)
        await reach(self.center, self.clock, lambda: self.speech.starts == 1)
        await advance(self.center, self.clock)
        operation = self.speech.find().operation_ref
        def states():
            return [entry for entry in self.center.workspace.inbox.values()
                    if getattr(entry.content, "operation_ref", None) == operation]
        initial = states()
        self.assertTrue(initial)
        base_count = len(initial)
        base_frame = self.center.get_latest_pss().frame_id
        frames = []
        for milliseconds in range(100, 1100, 100):
            self.speech.progress(milliseconds)
            await advance(self.center, self.clock)
            frame = self.center.get_latest_pss()
            frames.append(frame.frame_id)
            snapshot = next(source.snapshot for source in frame.sources if source.subsystem_id == "execution.speech")
            self.assertEqual(snapshot.domain_state[0].progress.confirmed_played_ms, milliseconds)
            if milliseconds < 1000:
                self.assertEqual(len(states()), base_count)
        self.assertEqual(len(set(frames)), 10)
        self.assertEqual(len(states()), base_count + 1)
        self.assertEqual(states()[-1].content.progress.confirmed_played_ms, 1000)
        for milliseconds in (1100, 1200):
            self.speech.progress(milliseconds)
            await advance(self.center, self.clock)
        self.assertEqual(len(states()), base_count + 1)
        source_version = self.center.gateway.get_operation(operation).subsystem_reply.value.request.version
        phase.update(version=2, interval=100, delta=100, command="attention-lower")
        self.submit("降低进度门槛", "attention-change")
        await reach(self.center, self.clock, lambda: self.center.attention.config.version == 3)
        self.assertEqual(states()[-1].content.progress.confirmed_played_ms, 1200)
        self.assertEqual(self.center.gateway.get_operation(operation).subsystem_reply.value.request.version, source_version)
        self.assertEqual(self.center.workspace.commands["attention-lower"].status, "applied")

    async def test_S5_terminal_suppresses_delayed_state_and_preserves_assigned_snapshot(self):
        hold = Barrier()
        first_state = []
        def script(context, step):
            if step == 0:
                return Proposal((Command("update_attention", ("large-thresholds",
                    AttentionPatch((AttentionRule("execution.speech", min_interval_ms=5000,
                                                   min_progress_delta_ms=5000),)), 1)),))
            return Proposal(result=SubjectRunResult(processed_entry_ids=assigned(context)))
        runner = RecordingRunner(ScenarioAdapter(script))
        await self.new_center(runner=runner)
        self.submit("减少播放进度打扰")
        await reach(self.center, self.clock, lambda: self.center.attention.config.version == 2)
        reply = await self.center.gateway.invoke("execution.speech",
                CapabilityRequest("terminal-progress", "speech.speak", SpeechArguments("等待终态")))
        await reach(self.center, self.clock, lambda: self.speech.starts == 1)
        operation = self.speech.find().operation_ref
        async def hold_state(context, step):
            hold.entered.set()
            first_state.append(context.text)
            await hold.release.wait()
            return Proposal(result=SubjectRunResult(processed_entry_ids=assigned(context)))
        runner.adapter = ScenarioAdapter(hold_state)
        await reach(self.center, self.clock, hold.entered.is_set)
        saved_input = runner.inputs[-1]
        saved_repr = repr(saved_input.workspace_view)
        self.assertTrue(any(getattr(self.center.workspace.inbox[entry_id].content, "operation_ref", None) == operation
                            for entry_id in saved_input.assigned_entries))
        self.speech.progress(1200)
        await advance(self.center, self.clock)
        self.speech.finish()
        await reach(self.center, self.clock, lambda: self.center.workspace.requests[reply.request_ref].result_ref is not None)
        terminal_entry = next(entry for entry in self.reports("operation.finished") if entry.report.operation_id == operation.operation_id)
        self.assertTrue(terminal_entry.acked)
        self.assertEqual(repr(saved_input.workspace_view), saved_repr)
        for _ in range(60):
            await advance(self.center, self.clock)
        self.assertFalse(any(getattr(entry.content, "operation_ref", None) == operation
                    and getattr(getattr(entry.content, "progress", None), "confirmed_played_ms", None) == 1200
                    for entry in self.center.workspace.inbox.values()))
        hold.open()
        await turns()

    async def test_S6_failed_receipt_keeps_observation_and_ack_loss_is_idempotent(self):
        hold = Barrier()
        async def script(context, step):
            hold.entered.set()
            await hold.release.wait()
            return Proposal(result=SubjectRunResult(processed_entry_ids=assigned(context)))
        runner = RecordingRunner(ScenarioAdapter(script))
        workspace = RejectingWorkspace()
        source = LostAckText("perception.user_text")
        await self.new_center(modules=[source, TimeQuerySubsystem(), SpeechSubsystem(), SimpleRagSubsystem()],
                              workspace=workspace, runner=runner)
        self.submit("准备一个合法分配", "already-owned")
        await reach(self.center, self.clock, hold.entered.is_set)
        old_input, service = runner.inputs[0], runner.services[0]
        blocked_reply = self.submit("此报告暂时无法保存", "receipt-blocked")
        self.assertIn(blocked_reply.request_ref, workspace.reservations)
        workspace.reject_receipts = True
        ids = []
        reference = None
        for _ in range(5):
            await advance(self.center, self.clock)
            frame = self.center.get_latest_pss()
            ids.append(frame.frame_id)
            item = next(item for item in frame.perception_items if item.content.request_id == "receipt-blocked")
            self.assertEqual(item.receipt_state, "observed_only")
            self.assertFalse(item.source_acked)
            reference = item.report_ref
        self.assertEqual(len(set(ids)), 5)
        subject_pss = service.read_pss()
        self.assertTrue(any(item.report_ref == reference and item.receipt_state == "observed_only"
                            and item.content.payload.input.text == "此报告暂时无法保存"
                            for item in subject_pss.perception_items))
        self.assertNotIn(reference, [entry.source_ref for entry in self.reports()])
        self.assertFalse(any(reference in refs for refs in source.ack_attempts))
        with self.assertRaises(WorkspaceError):
            service.adopt_observation(reference)
        with self.assertRaises(WorkspaceError):
            service.save_workspace(WorkspacePatch(activities=(ActivityRecord("unowned", old_input.run_id,
                                     evidence_ids=(reference.report_id,), summary="不能保存未拥有依据"),)))
        with self.assertRaises(WorkspaceError):
            service.prepare_action(ActionDraft("unowned", "illegal", "execution.speech", "speech.speak",
                                               SpeechArguments("不允许派发"), evidence_ids=(reference.report_id,)))
        with self.assertRaises(WorkspaceError):
            workspace.commit_run(old_input.run_id, old_input.lease,
                                SubjectRunResult(processed_entry_ids=(reference.report_id,)))
        self.assertEqual(self.speech.starts, 0)
        self.assertNotIn("unowned", workspace.activities)
        source.lose_ack_for = reference
        source.lose_next_ack = True
        workspace.reject_receipts = False
        await reach(self.center, self.clock, lambda: any(entry.source_ref == reference for entry in self.reports()))
        await reach(self.center, self.clock, lambda: next(entry for entry in self.reports() if entry.source_ref == reference).acked)
        entry = next(entry for entry in self.reports() if entry.source_ref == reference)
        self.assertEqual(source.lost_refs, [(reference,)])
        self.assertEqual(entry.ack_attempts, 2)
        self.assertEqual(sum(entry.source_ref == reference for entry in self.reports()), 1)
        self.assertEqual(len([flow for flow in workspace.flows.values() if flow.source_ref == reference]), 2)
        self.assertEqual(len([intent for intent in workspace.requests.values() if intent.source_ref == reference]), 2)
        matching_acks = [reply for refs, reply in zip(source.ack_attempts, source.ack_replies) if reference in refs]
        self.assertEqual(matching_acks[0].items[0].status, "acked")
        self.assertEqual(matching_acks[-1].items[0].status, "already_acked")
        acknowledgement_times = [when for refs, when in zip(source.ack_attempts, source.ack_times) if reference in refs]
        self.assertGreaterEqual(acknowledgement_times[1] - acknowledgement_times[0] + 1e-9,
                                self.center.config.ack_retry_ms / 1000)
        boundary_snapshot = next(snapshot for snapshot in workspace.receipt_boundary_snapshots if snapshot["source_ref"] == reference)
        self.assertEqual(len(boundary_snapshot["flow_requests"]), 2)
        self.assertEqual(boundary_snapshot["reserved"], (True, True))
        hold.open()
        await reach(self.center, self.clock, lambda: next(entry for entry in self.reports() if entry.source_ref == reference).processed)
        self.center.gateway.get_request(blocked_reply.request_ref)
        await advance(self.center, self.clock)
        self.assertEqual(sum(entry.source_ref == reference for entry in self.reports()), 1)

    async def test_S6_result_reservation_survives_new_work_capacity_pressure(self):
        workspace = WorkspaceStore(WorkspaceLimits(max_inbox_records=10))
        await self.new_center(workspace=workspace, runner=RecordingRunner(ScenarioAdapter(absorb)))
        reply = await self.center.gateway.invoke("execution.speech",
                    CapabilityRequest("reserved-speech", "speech.speak", SpeechArguments("保留终态容量")))
        self.assertIsInstance(reply.subsystem_reply, Accepted, reply)
        await reach(self.center, self.clock, lambda: self.speech.starts == 1)
        self.assertIn(reply.request_ref, workspace.reservations)
        admissions = []
        for i in range(20):
            candidate = self.center.gateway.accept_text("perception.user_text",
                    UserTextInput("fill-" + str(i), "容量测试" + str(i), InputSource("acceptance", "capacity")))
            admissions.append(candidate)
            if isinstance(candidate.subsystem_reply, Rejected):
                break
        self.assertTrue(any(isinstance(item.subsystem_reply, Accepted) for item in admissions))
        self.assertIsInstance(admissions[-1].subsystem_reply, Rejected)
        self.assertEqual(admissions[-1].gateway_error, "capacity_exceeded")
        self.assertIn(reply.request_ref, workspace.reservations)
        self.speech.finish()
        await reach(self.center, self.clock, lambda: workspace.requests[reply.request_ref].result_ref is not None)
        entry = workspace.entry_for_report(workspace.requests[reply.request_ref].result_ref)
        self.assertEqual(entry.report.payload.outcome, "succeeded")
        self.assertNotIn(reply.request_ref, workspace.reservations)
        self.assertEqual(sum(item.report is not None and item.report.request_id == "reserved-speech"
                             for item in workspace.inbox.values()), 1)

    async def s7_waits(self, *, combined=False, interrupt=False):
        stage_gate = Barrier()
        commit_gate = Barrier(open=not interrupt)
        shared = {"first": None, "specs": ()}
        async def script(context, step):
            if shared["first"] is None:
                shared["first"] = context.run_id
            if context.run_id != shared["first"]:
                return Proposal(result=SubjectRunResult(processed_entry_ids=assigned(context)))
            if step == 0:
                patch = WorkspacePatch(affairs=(AffairWrite("wait-Q", "等待语音", status="waiting"),
                                                AffairWrite("wait-F", "等待记忆", status="waiting")),
                    activities=(ActivityRecord("waiting", context.run_id, ("wait-Q", "wait-F"),
                                                assigned(context), "分别等待实际终结", "wait"),))
                return Proposal((Command("save_workspace", (patch,)),))
            if step == 1:
                await stage_gate.wait()
                deadline = self.clock.monotonic() + .5
                shared["deadline"] = deadline
                shared["specs"] = (
                    ContinuationSpec("wait-request", ("wait-Q",), deadline,
                                     (ContinuationCondition("request_terminal", shared["request"]),), "语音实际终结"),
                    ContinuationSpec("wait-flow", ("wait-F",), deadline,
                                     (ContinuationCondition("flow_terminal", shared["flow"]),), "自动记忆已回应"))
                return Proposal(tuple(Command("request_continuation", (spec,)) for spec in shared["specs"]))
            await commit_gate.wait()
            return Proposal(result=SubjectRunResult(processed_entry_ids=assigned(context),
                                                    continuations=shared["specs"], reason="waiting"))
        runner = RecordingRunner(ScenarioAdapter(script))
        await self.new_center(runner=runner)
        self.submit("两个事务分别等待，记忆先返回")
        await reach(self.center, self.clock, stage_gate.entered.is_set)
        await reach(self.center, self.clock, lambda: bool(self.center.workspace.flows) and
                    all(flow.status == "succeeded" for flow in self.center.workspace.flows.values()))
        shared["flow"] = next(iter(self.center.workspace.flows))
        reply = await self.center.gateway.invoke("execution.speech",
                    CapabilityRequest("waited-speech", "speech.speak", SpeechArguments("等待失败证据")))
        shared["request"] = reply.request_ref
        await reach(self.center, self.clock, lambda: self.speech.starts == 1)
        stage_gate.open()
        await reach(self.center, self.clock, lambda: bool(shared["specs"]))
        if interrupt:
            await reach(self.center, self.clock, commit_gate.entered.is_set)
            self.assertEqual(len(self.center.workspace.continuations), 0)
            self.center.interrupt_subject("before-continuation-commit")
            commit_gate.open()
            await turns()
            for _ in range(10):
                await advance(self.center, self.clock)
            self.assertEqual(len(self.center.workspace.continuations), 0)
            self.assertEqual(self.center.workspace.affairs["wait-Q"].status, "waiting")
            return
        await reach(self.center, self.clock, lambda: len(self.center.workspace.continuations) == 2)
        if combined:
            self.speech.finish("failed")
        # Explicitly inspect eligibility before the earliest continuation instant.
        while self.clock.monotonic() + .1 < shared["deadline"] - 1e-9:
            await advance(self.center, self.clock)
            self.assertTrue(all(record.status == "active" for record in self.center.workspace.continuations.values()))
        await reach(self.center, self.clock, lambda: self.center.workspace.continuations["wait-flow"].status == "consumed")
        if not combined:
            self.assertEqual(self.center.workspace.continuations["wait-request"].status, "active")
            self.speech.unknown()
            await reach(self.center, self.clock, lambda: self.center.gateway.get_request(reply.request_ref).subsystem_reply.value.knowledge == "unknown")
            self.assertEqual(self.center.workspace.continuations["wait-request"].status, "active")
            self.speech.finish("failed")
        await reach(self.center, self.clock, lambda: self.center.workspace.continuations["wait-request"].status == "consumed")
        consumers = {}
        for run in self.center.workspace.runs.values():
            for cid in run.trigger.continuation_ids:
                consumers[cid] = consumers.get(cid, 0) + 1
        self.assertEqual(consumers, {"wait-flow": 1, "wait-request": 1})
        for record in self.center.workspace.continuations.values():
            consumed_at = next(event.monotonic for event in self.center.trace
                if event.event == "run_claimed" and record.consumed_by in event.refs)
            self.assertGreaterEqual(consumed_at + 1e-9, record.spec.not_before)
        for entry in self.reports():
            if entry.processed:
                self.assertEqual(sum(entry.entry_id in run.assigned_entries for run in self.center.workspace.runs.values()
                                     if run.status == "committed"), 1)
        self.assertEqual(self.center.workspace.affairs["wait-Q"].status, "waiting")
        self.assertEqual(self.center.workspace.affairs["wait-F"].status, "waiting")

    async def test_S7_condition_precedes_registration_and_failure_satisfies_other_wait(self):
        await self.s7_waits()

    async def test_S7_two_satisfied_conditions_consumed_once(self):
        await self.s7_waits(combined=True)

    async def test_S7_staged_continuations_do_not_survive_interrupted_commit(self):
        await self.s7_waits(interrupt=True)

    async def test_S7_three_run_chain_budget_and_independent_new_input(self):
        specs = {}
        def script(context, step):
            if step == 0:
                spec = ContinuationSpec("continue-" + context.run_id, not_before=self.clock.monotonic() + .2,
                                        reason="有限内部继续")
                specs[context.run_id] = spec
                return Proposal((Command("request_continuation", (spec,)),))
            return Proposal(result=SubjectRunResult(processed_entry_ids=assigned(context),
                                continuations=(specs[context.run_id],), reason="budget_yield"))
        runner = RecordingRunner(ScenarioAdapter(script))
        await self.new_center(runner=runner, config=CenterConfig(auto_pump=False, rules=(), chain_max_runs=3,
                                                                 continuation_min_interval_ms=200))
        self.submit("启动有限内部推演")
        await reach(self.center, self.clock, lambda: len(self.center.workspace.runs) == 3)
        for _ in range(10):
            await advance(self.center, self.clock)
        self.assertEqual(len(self.center.workspace.runs), 3)
        self.assertTrue(any(event.event == "chain_suspended" and "chain_budget_exhausted" in event.details
                            for event in self.center.trace))
        self.assertEqual(len({run.trigger.chain_id for run in self.center.workspace.runs.values()}), 1)
        self.assertTrue(any(record.status == "active" for record in self.center.workspace.continuations.values()))
        first_frames = self.center.get_latest_pss().frame_id
        self.submit("独立新信息开启另一条链", "independent-input")
        await reach(self.center, self.clock, lambda: len(self.center.workspace.runs) == 6)
        for _ in range(10):
            await advance(self.center, self.clock)
        self.assertEqual(len(self.center.workspace.runs), 6)
        self.assertEqual(len({run.trigger.chain_id for run in self.center.workspace.runs.values()}), 2)
        self.assertNotEqual(first_frames, self.center.get_latest_pss().frame_id)

    async def s7_no_progress(self, errors=False):
        def script(context, step):
            if errors:
                return ReasoningFailure("controlled_model_error", "Persistent prescribed model boundary failure")
            return Proposal(result=SubjectRunResult())
        runner = RecordingRunner(ScenarioAdapter(script))
        await self.new_center(runner=runner, config=CenterConfig(auto_pump=False, rules=(), chain_max_runs=3))
        self.submit("保留未处理责任")
        for _ in range(20):
            await advance(self.center, self.clock)
        count = len(runner.inputs)
        self.assertEqual(count, 3)
        self.assertTrue(all(not entry.processed for entry in self.reports("input.received")))
        self.assertTrue(all(not entry.eligible for entry in self.reports("input.received")))
        for _ in range(10):
            await advance(self.center, self.clock)
        self.assertEqual(len(runner.inputs), count)
        self.assertTrue(all(run.end_reason for run in self.center.workspace.runs.values()))

    async def test_S7_unchanged_release_has_finite_retry_budget(self):
        await self.s7_no_progress()

    async def test_S7_persistent_reasoning_failure_has_finite_retry_budget(self):
        await self.s7_no_progress(errors=True)

    async def s9(self, *, cancel_waiter=False):
        class ClosingMemory(SimpleRagSubsystem):
            def __init__(self):
                super().__init__()
                self.closure_observations = []
                self.completed_calls = []
            async def _execute(self, record):
                await super()._execute(record)
                self.completed_calls.append((record.ref, self._clock.monotonic()))
            async def stop(self, options):
                self.closure_observations.append((self._clock.monotonic(), tuple(self.completed_calls)))
                return await super().stop(options)
        memory = ClosingMemory()
        def prepare_stop(context, step):
            if context_items(context, "affairs"):
                return absorb(context, step)
            return Proposal(result=SubjectRunResult(patch=WorkspacePatch(
                affairs=(AffairWrite("stop-unfinished", "停止后仍需负责的事务", "尚缺关键材料", status="waiting"),),
                activities=(ActivityRecord("stop-preparation", context.run_id, ("stop-unfinished",),
                                            assigned(context), "停止不是事务完成"),)), processed_entry_ids=assigned(context)))
        runner = RecordingRunner(ScenarioAdapter(prepare_stop))
        await self.new_center(modules=[UserTextSubsystem(), TimeQuerySubsystem(), SpeechSubsystem(), memory], runner=runner)
        self.submit("准备停止时保留的未完事务", "stop-setup")
        await reach(self.center, self.clock, lambda: "stop-unfinished" in self.center.workspace.affairs
                    and self.center.workspace.active_run is None and bool(self.center.workspace.flows)
                    and all(flow.status == "succeeded" for flow in self.center.workspace.flows.values()))
        retained_affair = self.center.workspace.affairs["stop-unfinished"]
        runner.adapter = ScenarioAdapter(absorb)
        voice = await self.center.gateway.invoke("execution.speech",
                CapabilityRequest("last-voice", "speech.speak", SpeechArguments("停止时尚未完成")))
        await reach(self.center, self.clock, lambda: self.speech.starts == 1)
        before = set(self.center.workspace.flows)
        last = self.submit("停止前最后一条已接纳信息", "U-last")
        self.assertEqual(set(self.center.workspace.flows), before)
        started = self.clock.monotonic()
        waiting = asyncio.create_task(self.center.stop(StopOptions(300, "cancel")))
        await turns()
        self.assertEqual(self.center.get_status()["phase"], "stopping")
        denied = self.center.gateway.accept_text("perception.user_text",
                    UserTextInput("after-stop", "不再接纳", InputSource("acceptance", "stop")))
        self.assertIsInstance(denied.subsystem_reply, Rejected)
        denied_call = await self.center.gateway.invoke("execution.time",
                    CapabilityRequest("after-stop-call", "clock.now", TimeArguments()))
        self.assertEqual(denied_call.gateway_error, "stopping")
        runs_at_stop = len(runner.inputs)
        await reach(self.center, self.clock, lambda: self.speech.find().stop.is_set())
        self.speech.unknown()
        await reach(self.center, self.clock, lambda: self.center.gateway.get_request(voice.request_ref).subsystem_reply.value.knowledge == "unknown")
        if cancel_waiter:
            waiting.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await waiting
            for _ in range(3):
                await advance(self.center, self.clock)
            self.assertEqual(self.center.get_status()["phase"], "stopping")
        else:
            await reach(self.center, self.clock, waiting.done, limit=6)
            result = waiting.result()
            self.assertEqual(result.phase, "stopping")
            self.assertTrue(any("execution.speech" in item for item in result.pending))
            self.assertGreaterEqual(self.clock.monotonic() - started + 1e-9, .3)
            self.assertLessEqual(self.clock.monotonic() - started, .4 + 1e-9)
        await reach(self.center, self.clock, lambda: len(set(self.center.workspace.flows) - before) == 2)
        flows = [flow for fid, flow in self.center.workspace.flows.items() if fid not in before]
        await reach(self.center, self.clock, lambda: all(self.center.workspace.flows[flow.flow_id].status == "succeeded" for flow in flows))
        self.assertEqual(len(runner.inputs), runs_at_stop)
        self.assertTrue(memory.closure_observations)
        completed_before_close = {ref for ref, _ in memory.closure_observations[0][1]}
        self.assertTrue({flow.request_ref for flow in flows}.issubset(completed_before_close))
        self.speech.finish("cancelled")
        second = asyncio.create_task(self.center.stop(StopOptions(2000, "cancel")))
        await reach(self.center, self.clock, second.done)
        self.assertEqual(second.result().phase, "stopped", second.result())
        final_input = next(entry for entry in self.reports("input.received") if entry.report.request_id == "U-last")
        self.assertTrue(final_input.acked)
        self.assertFalse(final_input.processed)
        self.assertEqual(self.center.workspace.affairs["stop-unfinished"], retained_affair)
        self.assertEqual(sum(event.event == "center_stopped" for event in self.center.trace), 1)
        self.assertTrue(all(entry.acked for entry in self.reports()))
        self.assertTrue(all(flow.status in ("succeeded", "failed") for flow in self.center.workspace.flows.values()))
        self.assertEqual(self.speech.starts, 1)

    async def test_S9_overall_shutdown_budget_preserves_last_input_and_unknown_operation(self):
        await self.s9()

    async def test_S9_cancelled_shutdown_waiter_keeps_owned_cleanup(self):
        await self.s9(cancel_waiter=True)

    async def s4(self, *, completion_wins=False):
        phase = {"wanted": "play", "claimed": set(), "runs": {}}
        def script(context, step):
            if context.run_id not in phase["runs"]:
                name = phase["wanted"]
                if name in phase["claimed"]:
                    return Proposal(result=SubjectRunResult(processed_entry_ids=assigned(context)))
                phase["claimed"].add(name)
                phase["runs"][context.run_id] = name
            name = phase["runs"][context.run_id]
            affairs = context_items(context, "affairs")
            version = affairs[0]["version"] if affairs else None
            if step == 0:
                text = {"play": "时间已知，地点缺失", "stop": "暂停说明，等待地点明确",
                        "judge": "操作虽成功，但没有说明地点，目标仍未达成", "filled": "时间15:00，地点二楼；现在完整说明"}[name]
                patch = WorkspacePatch(affairs=(AffairWrite("full-explanation", "完整说明时间与地点", text,
                        "用户获得完整时间与地点", "waiting" if name != "play" else "open", expected_version=version),),
                        activities=(ActivityRecord("activity-" + name, context.run_id, ("full-explanation",),
                            assigned(context), text, "cancel" if name == "stop" else "understand"),))
                return Proposal((Command("save_workspace", (patch,)),))
            if name in ("play", "filled"):
                if step == 1:
                    draft = ActionDraft("activity-" + name, "speech-" + name, "execution.speech", "speech.speak",
                        SpeechArguments("周五十五点" if name == "play" else "周五十五点在二楼"),
                        ("full-explanation",), (("full-explanation", (version or 0) + 1),),
                        "初次说明时间" if name == "play" else "地点已补齐，用户重新要求完整说明", assigned(context),
                        supersedes_action_id=context_items(context, "actions")[0]["action_id"] if name == "filled" else None)
                    return Proposal((Command("prepare_action", (draft,)),))
                if step == 2:
                    value = context.data["feedback"][-1]
                    self.assertEqual(value["status"], "ok", value)
                    return Proposal((Command("invoke_action", (ActionRef(value["value"]["action_id"]),)),))
            if name == "stop":
                if step == 1:
                    action = context_items(context, "actions")[0]
                    return Proposal((Command("get_action", (ActionRef(action["action_id"]),)),))
                if step == 2:
                    operation = context.data["feedback"][-1]["value"]["request"]["operation_ref"]
                    return Proposal((Command("cancel_operation", ("stop-original", OperationRef(**operation), "等待地点明确")),))
            return Proposal(result=SubjectRunResult(processed_entry_ids=assigned(context), reason="waiting"))
        runner = RecordingRunner(ScenarioAdapter(script))
        await self.new_center(runner=runner)
        self.submit("请说明会议时间和地点")
        await reach(self.center, self.clock, lambda: self.speech.starts == 1)
        original_action = next(iter(self.center.workspace.actions.values()))
        original_ref = original_action.request_ref
        original_operation = self.speech.find().operation_ref
        await reach(self.center, self.clock, lambda: self.center.workspace.active_run is None)
        self.assertEqual(self.center.gateway.get_operation(original_operation).subsystem_reply.value.request.state, "running")
        phase["wanted"] = "stop"
        self.submit("先停一下，等地点确认了再说", "stop-change")
        await reach(self.center, self.clock, lambda: "stop-original" in self.center.workspace.commands)
        reply = self.center.workspace.commands["stop-original"].reply.subsystem_reply
        self.assertEqual(reply.status, "accepted")
        self.assertEqual(reply.snapshot.request.state, "running")
        self.speech.unknown()
        await reach(self.center, self.clock, lambda: self.center.gateway.get_operation(original_operation).subsystem_reply.value.request.knowledge == "unknown")
        # A second output is admitted at the host boundary but the device remains serial.
        queued = await self.center.gateway.invoke("execution.speech",
                    CapabilityRequest("queued-behind-unknown", "speech.speak", SpeechArguments("排队测试")))
        self.assertIsInstance(queued.subsystem_reply, Accepted)
        for _ in range(3):
            await advance(self.center, self.clock)
            snapshot = self.center.gateway.get_operation(original_operation).subsystem_reply.value
            self.assertEqual(snapshot.request.knowledge, "unknown")
            self.assertIsNone(snapshot.request.result_report)
            self.assertEqual(self.speech.starts, 1)
        # Cancel the queued probe through a real subject command, before device release.
        probe = queued.subsystem_reply.receipt.operation_ref
        previous_adapter = runner.adapter
        def cancel_probe(context, step):
            return Proposal((Command("cancel_operation", ("cancel-queued-probe", probe, "仅测试设备排队")),),
                            SubjectRunResult(processed_entry_ids=assigned(context)))
        runner.adapter = ScenarioAdapter(cancel_probe)
        self.submit("取消排队的测试输出", "cancel-probe")
        await reach(self.center, self.clock, lambda: "cancel-queued-probe" in self.center.workspace.commands)
        await reach(self.center, self.clock, lambda: self.center.workspace.active_run is None)
        runner.adapter = previous_adapter
        if completion_wins:
            phase["wanted"] = "judge"
        self.speech.finish("succeeded" if completion_wins else "cancelled", original_operation)
        await reach(self.center, self.clock, lambda: self.center.workspace.requests[original_ref].result_ref is not None)
        terminal = self.center.workspace.entry_for_report(self.center.workspace.requests[original_ref].result_ref)
        self.assertEqual(terminal.report.payload.outcome, "succeeded" if completion_wins else "cancelled")
        self.assertTrue(terminal.report.payload.effects.cancel_requested)
        self.assertTrue(terminal.report.payload.effects.output_stopped_confirmed)
        self.assertEqual(terminal.report.payload.effects.playback_completed, completion_wins)
        self.assertEqual(self.speech.starts, 1)
        self.assertEqual(sum(entry.report.operation_id == original_operation.operation_id
                             for entry in self.reports("operation.finished")), 1)
        self.assertEqual(self.center.workspace.affairs["full-explanation"].status, "waiting")
        if completion_wins:
            await reach(self.center, self.clock, lambda: "activity-judge" in self.center.workspace.activities)
            self.assertIn("目标仍未达成", self.center.workspace.affairs["full-explanation"].understanding)
            phase["wanted"] = "filled"
            self.submit("地点确定二楼，请完整说明", "place-confirmed")
            await reach(self.center, self.clock, lambda: self.speech.starts == 2)
            actions = tuple(self.center.workspace.actions.values())
            self.assertEqual(len(actions), 2)
            self.assertEqual(len({action.request_ref for action in actions}), 2)
            self.assertTrue(any("地点已补齐" in action.draft.reason for action in actions))
            self.assertTrue(any(action.draft.supersedes_action_id == original_action.action_id for action in actions))
            self.assertEqual(self.center.workspace.entry_for_report(self.center.workspace.requests[original_ref].result_ref), terminal)
            self.speech.finish()

    async def test_S4_cancel_acceptance_unknown_then_actual_cancel(self):
        await self.s4()

    async def test_S4_completion_wins_cancel_but_goal_waits_for_location(self):
        await self.s4(completion_wins=True)


    async def s6_result_race(self, *, sample_first):
        class ReturnBarrierTime(TimeQuerySubsystem):
            def __init__(self):
                super().__init__()
                self.return_barrier = Barrier(open=not sample_first)
                self.execution_count = 0
                self.finished_report = None
            async def _execute(self, record):
                self.execution_count += 1
                await super()._execute(record)
            async def call(self, request, wait=WaitOptions()):
                reply = await super().call(request, wait)
                if isinstance(reply, Completed):
                    self.finished_report = reply.report
                    await self.return_barrier.wait()
                return reply
        clock_module = ReturnBarrierTime()
        final_gate = Barrier()
        direct_seen = asyncio.Event()
        state = {"first": None, "result_entry": None}
        async def script(context, step):
            if state["first"] is None:
                state["first"] = context.run_id
            if context.run_id != state["first"]:
                return Proposal(result=SubjectRunResult(processed_entry_ids=assigned(context)))
            if step == 0:
                patch = WorkspacePatch(activities=(ActivityRecord("query-clock", context.run_id,
                                     evidence_ids=assigned(context), summary="以时间读数参与当前理解"),))
                return Proposal((Command("save_workspace", (patch,)),))
            if step == 1:
                return Proposal((Command("prepare_action", (ActionDraft("query-clock", "one-time-read", "execution.time",
                                    "clock.now", TimeArguments(), reason="核对当前时间", evidence_ids=assigned(context)),)),))
            if step == 2:
                action = ActionRef(context.data["feedback"][-1]["value"]["action_id"])
                return Proposal((Command("invoke_action", (action, WaitOptions(1000))),))
            reply = context.data["feedback"][-1]["value"]
            self.assertEqual(reply["delivery_state"], "received", reply)
            self.assertIn("2030-01-01", reply["subsystem_reply"]["report"]["payload"]["value"]["instant_utc"])
            state["result_entry"] = reply["entry_id"]
            direct_seen.set()
            await final_gate.wait()
            return Proposal(result=SubjectRunResult(processed_entry_ids=tuple(dict.fromkeys(assigned(context) + (state["result_entry"],)))))
        runner = RecordingRunner(ScenarioAdapter(script))
        await self.new_center(modules=[UserTextSubsystem(), clock_module, SpeechSubsystem(), SimpleRagSubsystem()], runner=runner,
                              config=CenterConfig(auto_pump=False, query_interval_ms=10000))
        self.submit("查询当前时间并在本次运行吸收")
        await reach(self.center, self.clock, clock_module.return_barrier.entered.is_set)
        original_report = clock_module.finished_report
        if sample_first:
            self.assertFalse(direct_seen.is_set())
            frame = await self.center.collect_once()
            observed = next(item for item in frame.state_items if item.report_ref == original_report.ref)
            self.assertEqual(observed.receipt_state, "observed_only")
            await self.center.tick()
            self.assertIsNotNone(self.center.workspace.entry_for_report(original_report.ref))
            clock_module.return_barrier.open()
        await reach(self.center, self.clock, direct_seen.is_set)
        entry = self.center.workspace.entry_for_report(original_report.ref)
        self.assertEqual(entry.assigned_run, state["first"])
        self.assertEqual(state["result_entry"], entry.entry_id)
        if not sample_first:
            frame = await self.center.collect_once()
            observed = next(item for item in frame.state_items if item.report_ref == original_report.ref)
            self.assertEqual(observed.receipt_state, "received")
        self.center.gateway.get_request(RequestRef(original_report.subsystem_id, original_report.instance_id, original_report.request_id))
        self.assertEqual(sum(e.source_ref == original_report.ref for e in self.reports()), 1)
        self.assertEqual(clock_module.execution_count, 1)
        final_gate.open()
        await reach(self.center, self.clock, lambda: self.center.workspace.entry_for_report(original_report.ref).processed)
        before = len(runner.inputs)
        self.center.gateway.get_request(RequestRef(original_report.subsystem_id, original_report.instance_id, original_report.request_id))
        for _ in range(10):
            await advance(self.center, self.clock)
        self.assertEqual(sum(entry.entry_id in run.assigned_entries for run in self.center.workspace.runs.values()), 1)
        self.assertTrue(self.center.workspace.entry_for_report(original_report.ref).processed)
        self.assertEqual(clock_module.execution_count, 1)

    async def test_S6_direct_result_arrives_before_sample_once(self):
        await self.s6_result_race(sample_first=False)

    async def test_S6_sample_arrives_before_direct_result_once(self):
        await self.s6_result_race(sample_first=True)
