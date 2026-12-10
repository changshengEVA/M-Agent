"""Workspace transactions exercised without any simulated business outcome."""

import unittest
from dataclasses import replace
from datetime import datetime, timezone

from m_agent.contracts.data import (
    Accepted, InputReceived, InputSource, OperationReceipt, OperationRef, RequestRef, ResultPayload, SpeechArguments,
    SubsystemReport, UserTextInput,
)
from m_agent.contracts.subject import SubjectRunResult
from m_agent.contracts.workspace import (
    ActionDraft, ActivityRecord, AffairWrite, ContinuationSpec, EvidenceLink,
    FlowDelivery, RequestIntent, RunBudget, RunTrigger, ViewLimits,
    WorkspaceError, WorkspaceLimits, WorkspacePatch, WorkspaceQuery,
)
from m_agent.workspace import WorkspaceStore


NOW = datetime(2026, 9, 12, tzinfo=timezone.utc)


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.store = WorkspaceStore(monotonic=lambda: self.now)

    def report(self, identity="one", subsystem="text", instance="text-1", result=False):
        payload = ResultPayload("succeeded") if result else InputReceived(
            UserTextInput(identity, "会议改到周五 15:00", InputSource("test", "session")), NOW)
        return SubsystemReport("report-" + identity, subsystem, instance, 1,
                               "request.finished" if result else "input.received", NOW, identity, payload)

    def receive(self, identity="one"):
        return self.store.receive_report(self.report(identity), NOW)

    def claim(self, entries=(), chain="chain", host=False):
        return self.store.claim_run(tuple(e.entry_id for e in entries), RunBudget(100),
                                    RunTrigger(chain, kind="host" if host else "entries"))

    def assert_code(self, code, call):
        with self.assertRaises(WorkspaceError) as caught:
            call()
        self.assertEqual(caught.exception.code, code)

    def save_affair(self, run, identity="meeting"):
        return self.store.save_workspace(run.run_id, run.lease, WorkspacePatch(
            affairs=(AffairWrite(identity, "会议安排", "周五 15:00"),),
            activities=(ActivityRecord("activity-" + identity, run.run_id,
                                       (identity,), run.assigned_entries, "理解变化"),)))

    def test_report_identity_ack_and_processing_are_separate(self):
        entry = self.receive()
        repeat = self.receive()
        self.assertEqual(entry.entry_id, repeat.entry_id)
        self.assertEqual(len(self.store.inbox), 1)
        self.store.record_ack(entry.source_ref, "acked")
        self.assertFalse(self.store.inbox[entry.entry_id].processed)
        run = self.claim((entry,))
        self.store.commit_run(run.run_id, run.lease, SubjectRunResult(processed_entry_ids=(entry.entry_id,)))
        self.assertTrue(self.store.inbox[entry.entry_id].processed)
        self.assertTrue(self.store.inbox[entry.entry_id].acked)
        self.assertEqual(self.store.pending_entries(), ())
        altered = replace(entry.report, sequence=2)
        self.assert_code("identity_conflict", lambda: self.store.receive_report(altered, NOW))

    def test_report_and_all_flows_are_atomic_with_reserved_results(self):
        self.store = WorkspaceStore(WorkspaceLimits(max_inbox_records=3), monotonic=lambda: self.now)
        source = self.report()
        source_ref = RequestRef("text", "text-1", "one")
        self.store.reserve_intent(RequestIntent(source_ref, "accept", object_argument := source.payload.input, "host"),
                                  4096, downstream_count=2, downstream_bytes=8192, flow_count=2,
                                  flow_bytes=16384, intent_count=2, intent_bytes=16384)
        self.assert_code("capacity_exceeded", lambda: self.store.reserve_intent(
            RequestIntent(RequestRef("time", "time-1", "extra"), "time", {}, "host"), 4096))
        flows = tuple(FlowDelivery(f"flow-{i}", "ingest", "0", source.ref, "rag", f"rag-{i}", "ingest",
                                   RequestRef("rag", f"rag-{i}", f"target-{i}")) for i in range(2))
        intents = tuple(RequestIntent(f.request_ref, "ingest", {}, "flow:" + f.flow_id,
                                      source_ref=source.ref, flow_id=f.flow_id) for f in flows)
        self.assert_code("invalid_reservation", lambda: self.store.receive_report(source, NOW, flows=flows))
        self.assertEqual(len(self.store.inbox), 0)
        self.assertEqual(len(self.store.flows), 0)
        self.assertEqual(len(self.store.reservations), 1)
        self.store.receive_report(source, NOW, flows=flows,
                                  flow_result_bytes={f.flow_id: 4096 for f in flows}, flow_intents=intents)
        self.assertEqual(len(self.store.flows), 2)
        for i, flow in enumerate(flows):
            report = self.report(f"target-{i}", "rag", f"rag-{i}", result=True)
            self.store.receive_report(report, NOW, eligible=False)
        self.assertEqual(len(self.store.inbox), 3)
        self.assertEqual(len(self.store.reservations), 0)
        self.assertTrue(all(f.status == "succeeded" for f in self.store.flows.values()))

    def test_checkpoints_survive_release_and_one_input_links_two_affairs(self):
        entry = self.receive()
        run = self.claim((entry,))
        self.save_affair(run, "meeting")
        self.save_affair(run, "speech")
        self.store.save_workspace(run.run_id, run.lease, WorkspacePatch(evidence_links=(
            EvidenceLink("both", entry.entry_id, ("meeting", "speech")),)))
        self.store.release_run(run.run_id, "interrupt")
        self.assertEqual(len(self.store.affairs), 2)
        self.assertEqual(len(self.store.evidence_links), 1)
        self.assertEqual(self.store.inbox[entry.entry_id].assigned_run, None)
        self.assertFalse(self.store.inbox[entry.entry_id].processed)

    def test_stale_final_patch_rejects_every_change_and_mark(self):
        entry = self.receive()
        run = self.claim((entry,))
        self.save_affair(run, "x")
        self.save_affair(run, "y")
        self.store.save_workspace(run.run_id, run.lease, WorkspacePatch(affairs=(
            AffairWrite("x", "X", "checkpoint", expected_version=1),)))
        result = SubjectRunResult(patch=WorkspacePatch(affairs=(
            AffairWrite("x", "X", "stale", expected_version=1),
            AffairWrite("y", "Y", "must not land", expected_version=1))), processed_entry_ids=(entry.entry_id,))
        self.assert_code("version_conflict", lambda: self.store.commit_run(run.run_id, run.lease, result))
        self.assertEqual(self.store.affairs["x"].understanding, "checkpoint")
        self.assertEqual(self.store.affairs["y"].version, 1)
        self.assertFalse(self.store.inbox[entry.entry_id].processed)

    def test_independent_new_receipt_does_not_conflict(self):
        entry = self.receive()
        run = self.claim((entry,))
        self.save_affair(run)
        new = self.receive("new")
        result = SubjectRunResult(patch=WorkspacePatch(affairs=(
            AffairWrite("meeting", "meeting", "updated", expected_version=1),)), processed_entry_ids=(entry.entry_id,))
        self.store.commit_run(run.run_id, run.lease, result)
        self.assertEqual(self.store.affairs["meeting"].version, 2)
        self.assertFalse(self.store.inbox[new.entry_id].processed)
        self.assertIsNone(self.store.inbox[new.entry_id].assigned_run)

    def test_only_owned_assigned_information_can_be_processed(self):
        entry = self.receive()
        run = self.claim((entry,))
        new = self.receive("new")
        self.assert_code("invalid_assignment", lambda: self.store.commit_run(run.run_id, run.lease,
            SubjectRunResult(processed_entry_ids=(new.entry_id,))))
        self.assert_code("invalid_reference", lambda: self.store.save_workspace(run.run_id, run.lease,
            WorkspacePatch(activities=(ActivityRecord("phantom", run.run_id, evidence_ids=("observed_only",)),))))
        self.assertEqual(len(self.store.activities), 0)
        assigned, errors = self.store.append_assignment(run.run_id, run.lease, (new.entry_id,))
        self.assertEqual(assigned, (new.entry_id,))
        self.assertFalse(errors)

    def test_revoked_lease_blocks_writes_until_old_coroutine_exits(self):
        run = self.claim((self.receive(),))
        self.store.revoke_run(run.run_id)
        self.assert_code("invalid_lease", lambda: self.store.save_workspace(run.run_id, run.lease, WorkspacePatch()))
        self.assert_code("invalid_lease", lambda: self.store.commit_run(run.run_id, run.lease, SubjectRunResult()))
        self.assertIsNone(self.claim(host=True))
        self.store.release_run(run.run_id)
        self.assertIsNone(self.claim(host=True))
        self.store.finish_run(run.run_id)
        self.assertIsNotNone(self.claim(host=True))

    def test_prepared_action_survives_release_and_abandon_releases_reservation(self):
        run = self.claim((self.receive(),))
        self.save_affair(run)
        draft = ActionDraft("activity-meeting", "say", "speech", "speech.speak", SpeechArguments("会议在15点"),
                            ("meeting",), (("meeting", 1),), "说明安排", run.assigned_entries)
        intent = RequestIntent(RequestRef("speech", "speaker", "fixed"), draft.capability, draft.arguments, run.run_id)
        action = self.store.prepare_action(run.run_id, run.lease, draft, intent, 4096)
        self.store.release_run(run.run_id)
        self.store.finish_run(run.run_id)
        next_run = self.claim(host=True)
        repeated = self.store.prepare_action(next_run.run_id, next_run.lease, draft, intent, 4096)
        self.assertEqual(repeated, action)
        self.assertEqual(repeated.originating_run, run.run_id)
        self.assert_code("identity_conflict", lambda: self.store.prepare_action(next_run.run_id, next_run.lease,
            replace(draft, arguments=SpeechArguments("different")), intent, 4096))
        self.store.abandon_action(next_run.run_id, next_run.lease, action.ref, 1, "user changed plan")
        self.assertNotIn(intent.request_ref, self.store.reservations)
        self.assertEqual(self.store.requests[intent.request_ref].status, "abandoned")

    def test_possibly_dispatched_action_cannot_be_abandoned(self):
        run = self.claim((self.receive(),))
        self.save_affair(run)
        draft = ActionDraft("activity-meeting", "say", "speech", "speak", SpeechArguments("hello"))
        intent = RequestIntent(RequestRef("speech", "speaker", "fixed"), "speak", draft.arguments, run.run_id)
        action = self.store.prepare_action(run.run_id, run.lease, draft, intent, 4096)
        self.store.record_dispatch(intent.request_ref, run.run_id)
        self.assert_code("possibly_dispatched", lambda: self.store.abandon_action(run.run_id, run.lease, action.ref, 1, "cancel"))
        self.assert_code("request_unresolved", lambda: self.store.release_reservation(intent.request_ref))

    def test_continuations_activate_only_on_exact_valid_final_commit(self):
        run = self.claim((self.receive(),))
        spec = self.store.stage_continuation(run.run_id, run.lease, ContinuationSpec("again", not_before=1.0))
        self.assertEqual(len(self.store.continuations), 0)
        self.assert_code("continuation_mismatch", lambda: self.store.commit_run(run.run_id, run.lease, SubjectRunResult()))
        self.store.commit_run(run.run_id, run.lease, SubjectRunResult(continuations=(spec,)))
        self.assertEqual(self.store.continuations["again"].status, "active")
        self.store.finish_run(run.run_id)
        self.now = 1.0
        next_run = self.store.claim_run(budget=RunBudget(100), trigger=RunTrigger("chain", "continuation"), continuation_ids=("again",))
        self.assertEqual(self.store.continuations["again"].consumed_by, next_run.run_id)

    def test_fixed_pages_keep_old_versions_and_expire(self):
        run = self.claim((self.receive(),))
        for identity in ("x", "y", "z"):
            self.save_affair(run, identity)
        view = self.store.build_view(run.run_id, run.lease, WorkspaceQuery(("affairs",)), ViewLimits(1, 4096))
        self.assertEqual(view.total_records, 3)
        self.assertEqual(view.items[0].record_id, "x")
        self.store.save_workspace(run.run_id, run.lease, WorkspacePatch(affairs=(AffairWrite("y", "Y", "new", expected_version=1),)))
        second = self.store.read_workspace(run.run_id, run.lease, cursor=view.cursor, limits=ViewLimits(1, 4096))
        self.assertEqual(second.items[0].version, 1)
        refreshed = self.store.build_view(run.run_id, run.lease, WorkspaceQuery(("affairs",), ("y",)), ViewLimits(1, 4096))
        self.assertEqual(refreshed.items[0].version, 2)
        self.store.release_run(run.run_id)
        self.assert_code("view_expired", lambda: self.store._page(run.run_id, run.lease, view.view_id, 0, ViewLimits()))

    def test_content_limit_does_not_prevent_end_record(self):
        self.store = WorkspaceStore(WorkspaceLimits(max_content_records=1), monotonic=lambda: self.now)
        entry = self.receive()
        run = self.claim((entry,))
        self.store.save_workspace(run.run_id, run.lease, WorkspacePatch(affairs=(AffairWrite("x", "X"),)))
        self.assert_code("capacity_exceeded", lambda: self.store.save_workspace(run.run_id, run.lease,
            WorkspacePatch(affairs=(AffairWrite("y", "Y"),))))
        self.store.commit_run(run.run_id, run.lease, SubjectRunResult(processed_entry_ids=(entry.entry_id,)))
        self.assertTrue(self.store.inbox[entry.entry_id].processed)

    def test_no_progress_retry_is_bounded_and_read_maps_are_isolated(self):
        entry = self.receive()
        for _ in range(3):
            run = self.claim((entry,))
            self.store.release_run(run.run_id)
            self.store.finish_run(run.run_id)
        self.assertFalse(self.store.pending_entries())
        with self.assertRaises(TypeError):
            self.store.inbox[entry.entry_id] = entry

    def test_late_receipt_preserves_reliable_terminal_and_fixed_operation(self):
        ref = RequestRef("speech", "speaker", "one")
        self.store.reserve_intent(RequestIntent(ref, "speak", SpeechArguments("hello"), "host"), 4096)
        operation = OperationRef("speech", "speaker", "operation")
        self.store.record_reply(ref, Accepted(OperationReceipt(ref, operation, NOW)), status="accepted")
        report = replace(self.report("one", "speech", "speaker", result=True), operation_id="operation")
        self.store.receive_report(report, NOW)
        self.store.record_reply(ref, Accepted(OperationReceipt(ref, operation, NOW)), status="accepted")
        self.assertEqual(self.store.requests[ref].status, "terminal")
        self.assertEqual(self.store.requests[ref].result_ref, report.ref)
        self.assert_code("identity_conflict", lambda: self.store.record_reply(ref,
            Accepted(OperationReceipt(ref, replace(operation, operation_id="other"), NOW))))

    def test_commands_remain_audited_after_failed_final_commit(self):
        run = self.claim((self.receive(),))
        self.save_affair(run)
        command = self.store.prepare_command(run.run_id, run.lease, "attention", "attention", (100, 100))
        self.store.record_command_reply(command.command_id, {"actual_version": 2})
        self.assert_code("version_conflict", lambda: self.store.commit_run(run.run_id, run.lease,
            SubjectRunResult(patch=WorkspacePatch(affairs=(AffairWrite("meeting", "wrong", expected_version=0),)))))
        self.assertEqual(self.store.get_command("attention").reply, {"actual_version": 2})
        returned = self.store.commands
        returned["attention"].reply["actual_version"] = 999
        self.assertEqual(self.store.get_command("attention").reply["actual_version"], 2)
        self.assert_code("identity_conflict", lambda: self.store.prepare_command(run.run_id, run.lease, "attention", "attention", (200, 100)))

    def test_command_capacity_reservation_is_held_between_prepare_and_apply(self):
        self.store = WorkspaceStore(WorkspaceLimits(max_intent_bytes=7000), monotonic=lambda: self.now)
        run = self.claim(host=True)
        self.store.prepare_command(run.run_id, run.lease, "one", "test", {}, reply_reserve_bytes=4096)
        self.assert_code("capacity_exceeded", lambda: self.store.prepare_command(run.run_id, run.lease, "two", "test", {}))
        self.assertNotIn("two", self.store.commands)
        self.store.record_command_reply("one", {"actual": "applied"})
        self.assertEqual(self.store.commands["one"].status, "applied")

    def test_default_overview_prioritizes_current_evidence_over_old_history(self):
        old = tuple(self.receive(str(i)) for i in range(10))
        run = self.claim((old[-1],))
        view = self.store.build_view(run.run_id, run.lease,
                                    WorkspaceQuery(("inbox", "affairs")), ViewLimits(1, 4096))
        self.assertEqual(view.items[0].record_id, old[-1].entry_id)
        self.assertTrue(view.truncated)

    def test_expired_cursor_public_read_reports_view_expired(self):
        entries = self.receive(), self.receive("two")
        run = self.claim(entries)
        view = self.store.build_view(run.run_id, run.lease, limits=ViewLimits(1, 4096))
        self.store.release_run(run.run_id)
        self.assert_code("view_expired", lambda: self.store.read_workspace(run.run_id, run.lease, cursor=view.cursor))

    def test_clock_binding_is_fixed_after_first_run(self):
        clock = lambda: 10.0
        self.store.bind_clock(clock)
        self.assertEqual(self.store.monotonic(), 10.0)
        self.claim(host=True)
        self.store.bind_clock(clock)
        self.assert_code("clock_conflict", lambda: self.store.bind_clock(lambda: 0.0))

    def test_deferred_entry_is_atomically_reassigned_with_its_continuation(self):
        entry = self.store.receive_report(self.report(), NOW, chain_id="chain")
        run = self.claim((entry,))
        spec = self.store.stage_continuation(run.run_id, run.lease, ContinuationSpec("resume", not_before=1.0))
        self.store.commit_run(run.run_id, run.lease, SubjectRunResult(
            deferred_entries=((entry.entry_id, "resume"),), continuations=(spec,), reason="waiting"))
        self.store.finish_run(run.run_id)
        self.assertFalse(self.store.pending_entries())
        self.assert_code("continuation_not_due", lambda: self.store.claim_run((entry.entry_id,), RunBudget(100),
            RunTrigger("chain", "continuation"), ("resume",)))
        self.assertIsNone(self.store.inbox[entry.entry_id].assigned_run)
        self.assertEqual(self.store.continuations["resume"].status, "active")
        self.now = 1.0
        resumed = self.store.claim_run((entry.entry_id,), RunBudget(100), RunTrigger("chain", "continuation"), ("resume",))
        self.assertEqual(resumed.assigned_entries, (entry.entry_id,))
        self.assertEqual(self.store.continuations["resume"].consumed_by, resumed.run_id)
        self.store.commit_run(resumed.run_id, resumed.lease, SubjectRunResult(processed_entry_ids=(entry.entry_id,)))
        self.store.finish_run(resumed.run_id)
        self.assert_code("continuation_consumed", lambda: self.store.claim_run((), RunBudget(100),
            RunTrigger("chain", "continuation"), ("resume",)))

    def test_reserved_downstreams_cannot_be_omitted_on_receipt(self):
        report = self.report()
        ref = RequestRef(report.subsystem_id, report.instance_id, report.request_id)
        self.store.reserve_intent(RequestIntent(ref, "receive", report.payload.input, "host"), 4096,
                                  downstream_count=2, downstream_bytes=8192, flow_count=2, flow_bytes=16384)
        self.assert_code("incomplete_obligations", lambda: self.store.receive_report(report, NOW))
        self.assertEqual(len(self.store.inbox), 0)
        self.assertIn(ref, self.store.reservations)

    def test_entry_metadata_slots_are_reserved_independently_of_report_body(self):
        self.store = WorkspaceStore(WorkspaceLimits(max_metadata_records=1, max_metadata_bytes=8192),
                                    monotonic=lambda: self.now)
        report = self.report()
        ref = RequestRef(report.subsystem_id, report.instance_id, report.request_id)
        self.store.reserve_intent(RequestIntent(ref, "receive", report.payload.input, "host"), 4096)
        self.assertEqual(self.store.capacity_usage()["metadata"], (1, 8192))
        self.assert_code("capacity_exceeded", lambda: self.store.receive_state("progress", {"ms": 1}, NOW))
        self.store.receive_report(report, NOW)
        self.assertEqual(self.store.capacity_usage()["metadata"], (1, 8192))
        self.assertEqual(len(self.store.reservations), 0)
        self.assert_code("capacity_exceeded", lambda: self.receive("extra"))

    def test_oversized_mutable_reasons_are_rejected_without_partial_updates(self):
        entry = self.receive()
        run = self.claim((entry,))
        self.save_affair(run)
        draft = ActionDraft("activity-meeting", "say", "speech", "speak", SpeechArguments("hello"))
        intent = RequestIntent(RequestRef("speech", "speaker", "fixed"), "speak", draft.arguments, run.run_id)
        action = self.store.prepare_action(run.run_id, run.lease, draft, intent, 4096)
        oversized = "界" * 171  # 513 UTF-8 bytes, not merely 513 code points.
        callbacks = (
            lambda: self.store.set_eligibility(entry.entry_id, False, oversized),
            lambda: self.store.record_ack(entry.source_ref, "acked", oversized),
            lambda: self.store.record_reply(intent.request_ref, status="rejected", error=oversized, release=True),
            lambda: self.store.abandon_action(run.run_id, run.lease, action.ref, 1, oversized),
            lambda: self.store.revoke_run(run.run_id, oversized),
            lambda: self.store.release_run(run.run_id, oversized),
            lambda: self.store.commit_run(run.run_id, run.lease,
                SubjectRunResult(deferred_entries=((entry.entry_id, oversized),))),
        )
        before = (self.store.inbox, self.store.requests, self.store.actions, self.store.runs, self.store.reservations)
        for callback in callbacks:
            self.assert_code("metadata_too_large", callback)
            self.assertEqual(before, (self.store.inbox, self.store.requests, self.store.actions,
                                      self.store.runs, self.store.reservations))

    def test_arbitrary_projection_content_cannot_bypass_metadata_budget(self):
        self.assert_code("metadata_too_large", lambda: self.store.receive_report(self.report(), NOW,
            projection={"summary": "x" * 8192}))
        self.assertEqual(len(self.store.inbox), 0)

    def test_flow_update_rejects_unbounded_error_before_writing(self):
        report = self.report()
        target = RequestRef("rag", "memory", "target")
        flow = FlowDelivery("flow", "ingest", "0", report.ref, "rag", "memory", "ingest", target)
        self.store.receive_report(report, NOW, flows=(flow,), flow_result_bytes={target: 4096})
        before = self.store.flows["flow"]
        self.assert_code("metadata_too_large", lambda: self.store.update_flow("flow", status="failed", error="x" * 513))
        self.assertEqual(self.store.flows["flow"], before)


if __name__ == "__main__":
    unittest.main()
