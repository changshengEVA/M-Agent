"""Cross-step service receipts through the real center and bounded runner."""
import json
import unittest

from m_agent.clock import ManualClock
from m_agent.contracts.control import CenterConfig
from m_agent.contracts.data import ReportRef, TimeArguments, WaitOptions
from m_agent.contracts.subject import Command, CommandResult, Proposal, SubjectRunInput, SubjectRunResult
from m_agent.contracts.workspace import (ActionDraft, ActionRef, ActivityRecord, AffairWrite,
    InboxEntry, RunBudget, RunRecord, RunTrigger, ViewItem, WorkspacePatch, WorkspaceQuery, WorkspaceView)
from m_agent.subject import SubjectRunner
from m_agent.subject.context import ContextBuilder, ServiceHistory
from integration_support import IntegratedHarness, ScenarioAdapter, absorb, assigned, reach
from test_integrated_workspace_scenarios import completed_message, input_texts


class ServiceHistoryTests(IntegratedHarness, unittest.IsolatedAsyncioTestCase):
    async def test_saved_versions_and_prepared_identity_survive_several_real_calls(self):
        clock = ManualClock()
        inspected = []
        def script(context, step):
            data = context.data
            if not any(text == "跨步核对当前时间" for _, text in input_texts(context)):
                return absorb(context, step)
            history = data["service_history"]["items"]
            if step == 0:
                self.assertEqual(history, [])
                return Proposal((Command("save_workspace", (WorkspacePatch(
                    affairs=(AffairWrite("history-affair", "核对当前时间", goal="保留实际查询结果"),),
                    activities=(ActivityRecord("history-activity", context.run_id, ("history-affair",), assigned(context), "准备真实时间查询"),)),)),))
            if step == 1:
                return Proposal((Command("read_workspace", (WorkspaceQuery(("affairs",)),)),))
            if step == 2:
                affair = data["feedback"][0]["value"]["items"][0]["value"]
                return Proposal((Command("prepare_action", (ActionDraft("history-activity", "clock", "execution.time", "clock.now",
                    TimeArguments("UTC"), (affair["affair_id"],), ((affair["affair_id"], affair["version"]),), evidence_ids=assigned(context)),)),))
            if step == 3:
                return Proposal((Command("invoke_action", (ActionRef(data["feedback"][0]["value"]["action_id"]), WaitOptions(100))),))
            if step == 4:
                # Neither the fixed initial view nor latest gateway reply has
                # the prepared action's identity. It is a prior service fact.
                self.assertFalse(any(item["kind"] == "actions" for item in data["workspace"]["items"]))
                self.assertEqual([item["method"] for item in data["feedback"]], ["invoke_action"])
                prepared = next(item for item in history if item["method"] == "prepare_action")
                saved = next(item for item in history if item["method"] == "save_workspace")
                self.assertEqual(saved["value"], [["history-affair", 1]])
                self.assertEqual(prepared["arguments"]["draft"]["expected_versions"], [["history-affair", 1]])
                inspected.append(prepared["value"]["action_id"])
                return Proposal((Command("get_action", (ActionRef(inspected[-1]),)),))
            actual = data["feedback"][0]["value"]["result"]
            self.assertEqual(actual["content"]["payload"]["outcome"], "succeeded")
            previous = next(item for item in history if item["method"] == "read_workspace")["value"]["items"][0]["value"]
            return Proposal(result=SubjectRunResult(patch=WorkspacePatch(affairs=(AffairWrite(
                previous["affair_id"], previous["title"], understanding=actual["content"]["payload"]["value"]["instant_utc"],
                goal=previous["goal"], status="resolved", completion_basis="已核对真实时钟报告", expected_version=previous["version"]),)),
                processed_entry_ids=assigned(context)))
        center, clock, _ = await self.new_center(clock=clock, runner=SubjectRunner(ScenarioAdapter(script), clock=clock),
            config=CenterConfig(auto_pump=False, run_context_bytes=32768))
        self.submit("跨步核对当前时间", "history-check")
        await reach(center, clock, lambda: completed_message(center, "跨步核对当前时间") and bool(inspected))
        self.assertEqual(center.workspace.affairs["history-affair"].status, "resolved")
        action = center.workspace.actions[inspected[0]]
        self.assertEqual(center.workspace.requests[action.request_ref].dispatch_count, 1)
        self.assertEqual(center.workspace.affairs["history-affair"].version, 2)

    def test_history_retention_and_context_budget_preserve_current_evidence(self):
        clock = ManualClock()
        history = ServiceHistory(max_records=32, max_bytes=32768)
        for step in range(50):
            history.append(step, {"action_ref": {"action_id": f"action-{step}"}}, CommandResult("get_action", "ok",
                {"action_id": f"action-{step}", "version": step + 1, "content": "历史长文" * 1000}))
        self.assertLessEqual(len(history.items), 32)
        self.assertLessEqual(history.encoded_bytes, 32768)
        self.assertGreater(history.omitted_records, 0)
        current = InboxEntry("entry-current", ReportRef("perception", "instance", "current"), {"text": "本次原始输入必须可读"}, clock.now())
        view = WorkspaceView("view", "run", (ViewItem("inbox", current.entry_id, 1, current),), None, 1, 0)
        source = SubjectRunInput("run", "NEVER-EXPOSE-LEASE", RunTrigger("chain"), (current.entry_id,), None, view, RunBudget(10.0, max_context_bytes=4000))
        context = ContextBuilder().build(source, history=history, step=50)
        self.assertLessEqual(context.byte_count, 4000)
        self.assertEqual(context.data["workspace"]["items"][0]["value"]["content"]["text"], "本次原始输入必须可读")
        self.assertGreater(context.data["service_history"]["omitted_records"], 0)
        self.assertTrue(context.truncated)
        self.assertNotIn("NEVER-EXPOSE-LEASE", context.text)
        self.assertEqual(context.data["service_history"]["items"][-1]["value"]["action_id"], "action-49")

    def test_nested_credentials_are_removed_from_feedback_and_history_projection(self):
        budget = RunBudget(10.0)
        record = RunRecord("run", "PRIVATE-RUN-LEASE", budget, RunTrigger("chain"), ())
        feedback = CommandResult("read_workspace", "ok", {"record": record, "lease": "PRIVATE-MAPPING-LEASE"})
        history = ServiceHistory()
        history.append(0, {"query": "bounded", "lease": "PRIVATE-ARGUMENT-LEASE"}, feedback)
        source = SubjectRunInput("run", "PRIVATE-INPUT-LEASE", RunTrigger("chain"), (), None,
            WorkspaceView("view", "run", (), None, 0, 0), budget)
        context = ContextBuilder().build(source, (feedback,), step=1, history=history)
        self.assertNotIn("PRIVATE-", context.text)
        self.assertNotIn('"lease"', context.text)
        self.assertNotIn("PRIVATE-", json.dumps(history.items))
        self.assertEqual(record.lease, "PRIVATE-RUN-LEASE")  # authoritative store is untouched


if __name__ == "__main__":
    unittest.main()
