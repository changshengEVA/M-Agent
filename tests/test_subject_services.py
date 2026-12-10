"""Additional controlled-service boundaries exercised through the real runner."""

from datetime import datetime
import unittest

from m_agent.clock import ManualClock
from m_agent.contracts.control import CenterConfig, PSSItem
from m_agent.contracts.data import OperationRef, SpeechArguments, SubsystemSnapshot
from m_agent.contracts.subject import Command, Proposal, SubjectRunResult
from m_agent.contracts.workspace import (ActionDraft, ActionRef, ActivityRecord,
    AffairWrite, ViewLimits, WorkspaceError, WorkspacePatch, WorkspaceQuery)
from m_agent.subject import SubjectRunner
from m_agent.workspace import WorkspaceStore
from integration_support import Barrier, IntegratedHarness, ScenarioAdapter, absorb, advance, assigned, context_items, reach
from test_integrated_workspace_scenarios import completed_message, input_texts, quiet


class RejectTerminalStore(WorkspaceStore):
    reject_terminal = False

    def receive_report(self, report, *args, **kwargs):
        if self.reject_terminal and report.kind == "operation.finished":
            raise WorkspaceError("injected_terminal_ingress", "Terminal report retention is temporarily unavailable")
        return super().receive_report(report, *args, **kwargs)


def time_state(frame):
    item = next(item for item in frame["state_items"]
                if item["subsystem_id"] == "execution.time" and item["object_id"] == "snapshot")
    raw = item["content"]
    assert raw["active_requests"] == [], "This fixture requires an unused clock subsystem"
    snapshot = SubsystemSnapshot(raw["version"], datetime.fromisoformat(raw["observed_at"]),
        raw["lifecycle"], raw["accepting_new_requests"], raw["unavailable_reason"],
        raw["pending_report_count"], raw["reserved_report_count"], (),
        tuple(tuple(pair) for pair in raw["domain_state"]))
    return PSSItem(item["kind"], item["subsystem_id"], item["instance_id"], item["object_id"],
        snapshot, datetime.fromisoformat(item["observed_at"]), receipt_state=item["receipt_state"],
        source_acked=item["source_acked"], version=item["version"])


class SubjectServicesBoundaryTests(IntegratedHarness, unittest.IsolatedAsyncioTestCase):
    async def test_call_budget_blocks_second_dispatch_and_preserves_first_effect(self):
        clock = ManualClock()
        denied = []
        def script(context, step):
            if step == 0 and not any(text == "验证调用预算" for _, text in input_texts(context)):
                return absorb(context, step)
            if step == 0:
                return Proposal((Command("save_workspace", (WorkspacePatch(
                    affairs=(AffairWrite("call-affair", "调用预算验证"),),
                    activities=(ActivityRecord("call-activity", context.run_id, ("call-affair",),
                                              assigned(context), "一次有效调用和一次被预算拒绝的调用"),)),)),
                    Command("prepare_action", (ActionDraft("call-activity", "first", "execution.speech",
                        "speech.speak", SpeechArguments("第一次"), ("call-affair",), (("call-affair", 1),),
                        "预算内的第一次调用", assigned(context)),))))
            if step in (1, 3):
                action_id = context.data["feedback"][-1]["value"]["action_id"]
                return Proposal((Command("invoke_action", (ActionRef(action_id),)),))
            if step == 2:
                return Proposal((Command("prepare_action", (ActionDraft("call-activity", "second", "execution.speech",
                    "speech.speak", SpeechArguments("第二次不应派发"), ("call-affair",), (("call-affair", 1),),
                    "检查新调用仍受同一次运行预算约束", assigned(context)),)),))
            if step == 4:
                feedback = context.data["feedback"][0]
                self.assertEqual(feedback["status"], "error")
                self.assertEqual(feedback["code"], "budget_exceeded")
                denied.append(context.run_id)
                return Proposal((Command("read_workspace", (WorkspaceQuery(("actions",)),)),))
            if step == 5:
                second = next(item["value"] for item in context.data["feedback"][0]["value"]["items"]
                              if item["value"]["draft"]["action_key"] == "second")
                return Proposal((Command("abandon_action", (ActionRef(second["action_id"]), "预算不足，放弃未派发动作")),))
            return absorb(context, step)
        runner = SubjectRunner(ScenarioAdapter(script), clock=clock)
        center, clock, speech = await self.new_center(runner=runner, clock=clock,
            config=CenterConfig(auto_pump=False, run_max_calls=1))
        self.submit("验证调用预算", "call-budget")
        await reach(center, clock, lambda: completed_message(center, "验证调用预算") and speech.starts == 1)
        actions = {action.draft.action_key: action for action in center.workspace.actions.values()}
        first = center.workspace.requests[actions["first"].request_ref]
        second = center.workspace.requests[actions["second"].request_ref]
        self.assertEqual(first.dispatch_count, 1)
        self.assertEqual(second.dispatch_count, 0)
        self.assertEqual(actions["second"].status, "abandoned")
        self.assertNotIn(second.request_ref, center.workspace.reservations)
        self.assertEqual(center.workspace.runs[denied[0]].calls, 1)
        self.assertEqual(speech.starts, 1)

    async def test_read_budget_is_charged_once_and_cannot_be_bypassed_by_a_new_view(self):
        clock = ManualClock()
        outcomes = []
        def script(context, step):
            if step == 0:
                return Proposal((Command("read_workspace", (WorkspaceQuery(("inbox",)),),
                    (("limits", ViewLimits(1, 2000)),)),))
            feedback = context.data["feedback"][0]
            outcomes.append((context.run_id, step, feedback["status"], feedback["code"]))
            if step == 1:
                self.assertEqual(feedback["status"], "ok")
                return Proposal((Command("read_workspace", (WorkspaceQuery(("affairs",)),)),))
            self.assertEqual(feedback["status"], "error")
            self.assertEqual(feedback["code"], "budget_exceeded")
            return absorb(context, step)
        runner = SubjectRunner(ScenarioAdapter(script), clock=clock)
        center, clock, speech = await self.new_center(runner=runner, clock=clock,
            config=CenterConfig(auto_pump=False, run_max_reads=1))
        self.submit("验证读取预算", "read-budget")
        await reach(center, clock, lambda: completed_message(center, "验证读取预算") and quiet(center))
        self.assertGreaterEqual(len(outcomes), 2)
        for run in center.workspace.runs.values():
            self.assertEqual(run.reads, 1)

    async def test_unreceived_operation_result_is_hidden_on_query_and_command_audit_reads(self):
        clock = ManualClock()
        store = RejectTerminalStore(monotonic=clock.monotonic)
        inspected = []
        def start(context, step):
            if not any(text == "开始受控播放" for _, text in input_texts(context)):
                return absorb(context, step)
            if step == 0:
                return Proposal((Command("save_workspace", (WorkspacePatch(
                    affairs=(AffairWrite("audit-affair", "核对原播放", status="waiting"),),
                    activities=(ActivityRecord("audit-activity", context.run_id, ("audit-affair",),
                                              assigned(context), "为审计读边界建立原始动作"),)),)),
                    Command("prepare_action", (ActionDraft("audit-activity", "speak", "execution.speech",
                        "speech.speak", SpeechArguments("受控播放"), ("audit-affair",), (("audit-affair", 1),),
                        "检查未接收报告的审计读取边界", assigned(context)),))))
            if step == 1:
                action_id = context.data["feedback"][-1]["value"]["action_id"]
                return Proposal((Command("invoke_action", (ActionRef(action_id),)),))
            return absorb(context, step)
        runner = SubjectRunner(ScenarioAdapter(start), clock=clock)
        center, clock, speech = await self.new_center(runner=runner, clock=clock, workspace=store)
        self.submit("开始受控播放", "audit-start")
        await reach(center, clock, lambda: speech.starts == 1 and completed_message(center, "开始受控播放"))
        store.reject_terminal = True
        speech.finish()
        await advance(center, clock)

        def probe(context, step):
            if not any(text == "检查审计结果" for _, text in input_texts(context)):
                return absorb(context, step)
            if step == 0:
                request = next(item for item in context_items(context, "requests") if item["capability"] == "speech.speak")
                operation = OperationRef(**request["operation_ref"])
                return Proposal((Command("query_operation", (operation,)),
                                 Command("cancel_operation", ("audit-terminal", operation, "核对终态"))))
            if step == 1:
                for feedback in context.data["feedback"]:
                    self.assertEqual(feedback["status"], "ok", feedback)
                    self.assertEqual(feedback["value"]["delivery_state"], "delivery_pending")
                    self.assertIsNone(feedback["value"]["subsystem_reply"])
                return Proposal((Command("get_command", ("audit-terminal",)),
                    Command("read_workspace", (WorkspaceQuery(("commands",), ("audit-terminal",)),))))
            for feedback in context.data["feedback"]:
                value = feedback["value"]
                command = value if feedback["method"] == "get_command" else value["items"][0]["value"]
                self.assertEqual(command["reply"]["delivery_state"], "delivery_pending")
                self.assertIsNone(command["reply"]["subsystem_reply"])
                inspected.append(feedback["method"])
            return absorb(context, step)
        runner.adapter = ScenarioAdapter(probe)
        self.submit("检查审计结果", "audit-probe")
        await reach(center, clock, lambda: completed_message(center, "检查审计结果") and quiet(center))
        self.assertEqual(inspected, ["get_command", "read_workspace"])
        raw = store.commands["audit-terminal"].reply
        self.assertIsNotNone(raw.subsystem_reply.snapshot.request.result_report)
        self.assertIsNone(center.entry_for(raw.subsystem_reply.snapshot.request.result_report.ref))
        store.reject_terminal = False
        runner.adapter = ScenarioAdapter(absorb)
        await reach(center, clock, lambda: center.entry_for(raw.subsystem_reply.snapshot.request.result_report.ref) is not None)

    async def test_held_state_can_be_adopted_after_cache_eviction_and_new_sample_reuses_evidence(self):
        clock = ManualClock()
        barrier = Barrier()
        evidence = []
        originals = []
        async def script(context, step):
            if step == 0 and not any(text == "保留本次观测" for _, text in input_texts(context)):
                return absorb(context, step)
            if step == 0:
                observed = time_state(context.data["pss"])
                originals.append(observed)
                await barrier.wait()
                return Proposal((Command("adopt_observation", (observed,)),))
            if step == 1:
                evidence.append(context.data["feedback"][0]["value"])
                return Proposal((Command("read_pss"),))
            if step == 2:
                current = time_state(context.data["feedback"][0]["value"])
                self.assertEqual(current.version, originals[0].version)
                self.assertGreater(current.observed_at, originals[0].observed_at)
                return Proposal((Command("adopt_observation", (current,)),))
            evidence.append(context.data["feedback"][0]["value"])
            return absorb(context, step)
        runner = SubjectRunner(ScenarioAdapter(script), clock=clock)
        center, clock, speech = await self.new_center(runner=runner, clock=clock,
            config=CenterConfig(auto_pump=False, run_timeout_ms=10000, frame_cache_size=4))
        self.submit("保留本次观测", "held-frame")
        await reach(center, clock, barrier.entered.is_set)
        run_id = center.scheduler.current_run.run_id
        for _ in range(8):
            await advance(center, clock)
        self.assertFalse(any(originals[0] in frame.state_items for frame in center.frames))
        barrier.open()
        await reach(center, clock, lambda: completed_message(center, "保留本次观测") and quiet(center))
        self.assertEqual(len(evidence), 2)
        self.assertEqual(evidence[0], evidence[1])
        entry = center.workspace.inbox[evidence[0]]
        self.assertEqual(entry.content.observed_at, originals[0].observed_at)
        self.assertEqual(center.workspace.runs[run_id].writes, 2)


if __name__ == "__main__":
    unittest.main()
