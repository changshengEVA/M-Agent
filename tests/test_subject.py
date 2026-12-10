"""Focused checks for the model boundary; integrated tests use real services."""

from dataclasses import replace
from datetime import datetime, timezone
import unittest

from m_agent.contracts.subject import Command, Proposal, SubjectRunInput, SubjectRunResult
from m_agent.contracts.workspace import (Affair, ContinuationSpec, InboxEntry, RunBudget, RunTrigger,
    ViewItem, WorkspaceError, WorkspacePatch, WorkspaceView)
from m_agent.subject import ContextBuilder, ScriptedReasoningAdapter, SubjectRunFailure, SubjectRunner


class Clock:
    def __init__(self): self.time = 1.0
    def monotonic(self): return self.time
    def now(self): return datetime(2026, 9, 12, tzinfo=timezone.utc)


def run_input(**budget):
    return SubjectRunInput("run-1", "SECRET-LEASE", RunTrigger("chain-1"), ("entry-1",),
        None, WorkspaceView("view-1", "run-1", (), None, 0, 0),
        RunBudget(deadline=10.0, **budget))


class SubjectBoundaryTests(unittest.IsolatedAsyncioTestCase):
    def test_large_observation_cache_cannot_starve_assigned_evidence_body(self):
        from m_agent.contracts.data import ReportRef
        current = InboxEntry("entry-1", ReportRef("perception", "instance", "report"),
                             {"text": "当前输入必须可读"}, Clock().now())
        view = WorkspaceView("view-1", "run-1", (ViewItem("inbox", "entry-1", 1, current),) + tuple(
            ViewItem("affairs", f"old-{index}", 1, Affair(f"old-{index}", "旧历史", "旧内容" * 1000))
            for index in range(100)), "view-1:101", 200, 99, truncated=True)
        pss = {"items": [{"subsystem_id": f"source-{index}", "report_ref": {"report_id": str(index)},
                          "content": "观测内容" * 100} for index in range(100)]}
        context = ContextBuilder().build(replace(run_input(max_context_bytes=5000), workspace_view=view, pss=pss))
        selected = next(item for item in context.data["workspace"]["items"] if item["record_id"] == "entry-1")
        self.assertFalse(selected["omitted"])
        self.assertEqual(selected["value"]["content"]["text"], "当前输入必须可读")
        self.assertTrue(context.truncated)
        self.assertLessEqual(context.byte_count, 5000)

    def test_context_counts_utf8_and_retains_omission_references(self):
        view = WorkspaceView("view-1", "run-1", tuple(
            ViewItem("affairs", f"affair-{index}", 2,
                     Affair(f"affair-{index}", "会议", "时间与地点" * 5000, status="waiting", version=2))
            for index in range(5)), "view-1:5", 20, 15, truncated=True)
        source = replace(run_input(max_context_bytes=2400), workspace_view=view)
        context = ContextBuilder().build(source)
        self.assertLessEqual(context.byte_count, 2400)
        self.assertEqual(context.byte_count, len(context.text.encode("utf-8")))
        self.assertNotIn("SECRET-LEASE", context.text)
        self.assertTrue(context.truncated)
        self.assertEqual(context.data["workspace"]["cursor"], "view-1:5")
        self.assertEqual(len(context.data["workspace"]["items"]), 5)
        self.assertTrue(all(item["omitted"] for item in context.data["workspace"]["items"]))
        self.assertEqual(context.data["workspace"]["items"][0]["value"]["status"], "waiting")
        data = context.data
        data["workspace"]["items"].clear()
        self.assertEqual(len(context.data["workspace"]["items"]), 5)
        self.assertEqual(len(view.items), 5)

    async def test_failed_batch_stops_and_actual_error_reaches_repair(self):
        events = []
        class Services:
            def save_workspace(self, patch):
                events.append("save")
                raise WorkspaceError("version_conflict", "affair v1 is stale")
            def prepare_action(self, draft):
                events.append("prepare")
        def script(context, step):
            if step == 0:
                return Proposal((Command("save_workspace", (WorkspacePatch(),)),
                                 Command("prepare_action", (None,))), SubjectRunResult())
            self.assertEqual(context.data["feedback"][0]["code"], "version_conflict")
            return Proposal(result=SubjectRunResult(processed_entry_ids=("entry-1",)))
        result = await SubjectRunner(ScriptedReasoningAdapter(script), clock=Clock()).run(run_input(), Services())
        self.assertEqual(events, ["save"])
        self.assertEqual(result.processed_entry_ids, ("entry-1",))

    async def test_script_errors_and_invalid_method_have_finite_repair_budget(self):
        adapter = ScriptedReasoningAdapter(lambda context: Proposal((Command("commit_run"),)))
        with self.assertRaises(SubjectRunFailure) as caught:
            await SubjectRunner(adapter, clock=Clock()).run(run_input(max_repairs=2), object())
        self.assertEqual(caught.exception.code, "invalid_command")
        self.assertEqual(adapter.calls, 3)

    async def test_deadline_checked_after_model_before_service_effect(self):
        clock = Clock()
        events = []
        class Services:
            def save_workspace(self, patch): events.append("save")
        def script(context):
            clock.time = 11
            return Proposal((Command("save_workspace", (WorkspacePatch(),)),), SubjectRunResult())
        result = await SubjectRunner(ScriptedReasoningAdapter(script), clock=clock).run(run_input(), Services())
        self.assertEqual(result.reason, "budget_yield")
        self.assertEqual(events, [])

    async def test_step_budget_preserves_staged_continuation_in_end_proposal(self):
        spec = ContinuationSpec("later", not_before=20.0, chain_id="chain-1")
        staged = []
        class Services:
            def request_continuation(self, value):
                staged.append(value)
                return value
        adapter = ScriptedReasoningAdapter([Proposal((Command("request_continuation", (spec,)),))])
        result = await SubjectRunner(adapter, clock=Clock()).run(run_input(max_steps=1), Services())
        self.assertEqual(result.reason, "budget_yield")
        self.assertEqual(result.continuations, (spec,))
        self.assertEqual(staged, [spec])

    async def test_checkpoint_does_not_commit_final_processed_marker(self):
        checkpoints = []
        class Services:
            def save_workspace(self, patch): checkpoints.append(patch)
        result_proposal = SubjectRunResult(processed_entry_ids=("entry-1",))
        adapter = ScriptedReasoningAdapter([Proposal((Command("save_workspace", (WorkspacePatch(),)),), result_proposal)])
        result = await SubjectRunner(adapter, clock=Clock()).run(run_input(), Services())
        self.assertIs(result, result_proposal)
        self.assertEqual(len(checkpoints), 1)


if __name__ == "__main__":
    unittest.main()
