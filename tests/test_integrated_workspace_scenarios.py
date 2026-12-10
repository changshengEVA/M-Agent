"""S2/S8: real subject decisions, independent workspace and atomic commits."""

from __future__ import annotations

import asyncio
from dataclasses import replace
import unittest

from m_agent.clock import ManualClock
from m_agent.contracts.control import AttentionPatch, AttentionRule, CenterConfig
from m_agent.contracts.data import InputReceived, SubsystemReport, TimeArguments, WaitOptions
from m_agent.contracts.subject import Command, Proposal, SubjectRunResult
from m_agent.contracts.workspace import (ActionDraft, ActionRef, ActivityRecord,
    AffairWrite, EvidenceLink, ViewLimits, WorkspacePatch, WorkspaceQuery)
from m_agent.subject import SubjectRunner
from integration_support import (Barrier, IntegratedHarness, ScenarioAdapter,
    absorb, advance, assigned, context_items, reach, turns)


def input_texts(context):
    selected = set(assigned(context))
    return [(item["entry_id"], item["content"]["payload"]["input"]["text"])
            for item in context_items(context, "inbox")
            if item.get("entry_id") in selected
            and item.get("content", {}).get("kind") == "input.received"]


def report_entry(center, text):
    return next((item for item in center.workspace.inbox.values()
        if isinstance(item.content, SubsystemReport)
        and isinstance(item.content.payload, InputReceived)
        and item.content.payload.input.text == text), None)


def completed_message(center, text):
    entry = report_entry(center, text)
    return entry is not None and entry.processed


def quiet(center):
    return (center.scheduler.task is None or center.scheduler.task.done()) and not any(
        item.eligible and not item.processed and item.deferred_reason is None
        for item in center.workspace.inbox.values())


def affairs(context):
    return {item["affair_id"]: item for item in context_items(context, "affairs")}


def revised(item, **changes):
    fields = {key: value for key, value in item.items() if key in {
        "affair_id", "title", "understanding", "goal", "status", "completion_basis", "concerns"}}
    fields["concerns"] = tuple(fields.get("concerns", ()))
    fields.update(changes, expected_version=item["version"])
    return AffairWrite(**fields)


class IntegratedWorkspaceScenarios(IntegratedHarness, unittest.IsolatedAsyncioTestCase):
    async def make_subject(self, callback, *, config=None, workspace=None):
        clock = ManualClock()
        adapter = ScenarioAdapter(callback)
        runner = SubjectRunner(adapter, clock=clock)
        center, clock, speech = await self.new_center(runner=runner, clock=clock,
                                                    config=config, workspace=workspace)
        return center, clock, speech, runner, adapter

    async def prepare_xy(self, *, histories=0, context_bytes=32768):
        def prepare(context, step):
            texts = input_texts(context)
            if not any(text == "准备 X 和 Y" for _, text in texts):
                return absorb(context, step)
            refs = assigned(context)
            activity = ActivityRecord("xy-initial", context.run_id, ("X", "Y"), refs,
                                      "两个独立事务的准备依据")
            history = tuple(ActivityRecord(f"history-{index:02}", context.run_id,
                ("X",), refs, f"真实历史标记 H{index:02}：" + "历史记录" * 70)
                for index in range(histories))
            return Proposal(result=SubjectRunResult(
                patch=WorkspacePatch(
                    affairs=(AffairWrite("X", "事务 X", "X v1"), AffairWrite("Y", "事务 Y", "Y v1")),
                    activities=(activity,) + history), processed_entry_ids=refs))
        center, clock, speech, runner, adapter = await self.make_subject(prepare,
            config=CenterConfig(auto_pump=False, run_context_bytes=context_bytes))
        self.submit("准备 X 和 Y", "xy-setup")
        await reach(center, clock, lambda: completed_message(center, "准备 X 和 Y") and quiet(center))
        self.assertEqual(set(center.workspace.affairs), {"X", "Y"})
        return center, clock, speech, runner

    async def test_S2_multi_affair_direct_result_silent_and_fresh_context(self):
        changed = "会议改到周五 15:00，地点还没定，先不要播报。"
        located = "地点确定在二楼，仍然不用播报"
        time_evidence = []

        def first(context, step):
            texts = input_texts(context)
            if any(text == "准备会议事务" for _, text in texts):
                return Proposal(result=SubjectRunResult(patch=WorkspacePatch(
                    affairs=(AffairWrite("meeting", "安排周五会议", "周五 14:00，地点待定", "明确会议安排"),
                             AffairWrite("explanation", "准备会议口头说明", "时间周五 14:00，等待地点", "说明完整安排", "waiting")),
                    activities=(ActivityRecord("meeting-initial", context.run_id,
                        ("meeting", "explanation"), assigned(context), "准备两个事务"),)),
                    processed_entry_ids=assigned(context)))
            if not any(text == changed for _, text in texts):
                return absorb(context, step)
            known = affairs(context)
            if step == 0:
                self.assertEqual(set(known), {"meeting", "explanation"})
                activity_id = context.run_id + "-time"
                return Proposal((
                    Command("save_workspace", (WorkspacePatch(activities=(ActivityRecord(
                        activity_id, context.run_id, ("meeting", "explanation"), assigned(context),
                        "查询当前时间以核对会议仍在未来"),)),)),
                    Command("prepare_action", (ActionDraft(activity_id, "read-time", "execution.time",
                        "clock.now", TimeArguments("UTC"), ("meeting", "explanation"),
                        tuple((key, known[key]["version"]) for key in known),
                        "核对会议时间", assigned(context)),))))
            if step == 1:
                reply = context.data["feedback"][-1]
                self.assertEqual(reply["status"], "ok", reply)
                action = reply["value"]
                action_id = action.get("action_id") or action.get("ref", {}).get("action_id")
                self.assertTrue(action_id, action)
                return Proposal((Command("invoke_action", (ActionRef(action_id), WaitOptions(1000))),))
            feedback = context.data["feedback"][0]
            self.assertEqual(feedback["status"], "ok", feedback)
            reply = feedback["value"]
            self.assertEqual(reply["delivery_state"], "received", reply)
            entry_id = reply["entry_id"]
            instant = reply["subsystem_reply"]["report"]["payload"]["value"]["instant_utc"]
            self.assertLess(instant, "2026-09-18T15:00:00+00:00")
            time_evidence.append((context.run_id, entry_id, instant))
            input_id = next(entry_id for entry_id, text in texts if text == changed)
            return Proposal(result=SubjectRunResult(patch=WorkspacePatch(
                affairs=(revised(known["meeting"], understanding="周五 15:00；地点待定", concerns=("等待地点",)),
                         revised(known["explanation"], understanding="周五 15:00；等待地点；用户要求保持沉默", status="waiting")),
                evidence_links=(EvidenceLink("change-both", input_id, ("meeting", "explanation"), "时间变更", "同一输入修订两个事务"),),
                activities=(ActivityRecord(context.run_id + "-understood", context.run_id,
                    ("meeting", "explanation"), (input_id, entry_id), "时间查询证实会议仍在未来；吸收变更并沉默"),)),
                processed_entry_ids=assigned(context) + (entry_id,)))

        center, clock, speech, runner, adapter = await self.make_subject(first)
        self.submit("准备会议事务", "meeting-setup")
        await reach(center, clock, lambda: completed_message(center, "准备会议事务") and quiet(center))
        original_ids = set(center.workspace.affairs)
        versions = {key: value.version for key, value in center.workspace.affairs.items()}
        self.submit(changed, "meeting-change")
        await reach(center, clock, lambda: completed_message(center, changed) and quiet(center))
        self.assertEqual(set(center.workspace.affairs), original_ids)
        self.assertEqual(len(time_evidence), 1)
        run_id, time_entry, _ = time_evidence[0]
        self.assertTrue(center.workspace.inbox[time_entry].processed)
        self.assertIn(time_entry, center.workspace.runs[run_id].assigned_entries)
        change_entry = report_entry(center, changed)
        self.assertEqual(sum(entry.source_ref == change_entry.source_ref for entry in center.workspace.inbox.values()), 1)
        link = center.workspace.evidence_links["change-both"]
        self.assertEqual(set(link.affair_ids), original_ids)
        self.assertEqual(link.entry_id, change_entry.entry_id)
        for key in original_ids:
            self.assertEqual(center.workspace.affairs[key].version, versions[key] + 1)
        run_count = len(center.workspace.runs)
        for _ in range(10):
            await advance(center, clock)
        self.assertEqual(len(center.workspace.runs), run_count)

        # No old adapter state supplies the original time or waiting reason.
        reconnect_observations = []
        def fresh(context, step):
            if not any(text == located for _, text in input_texts(context)):
                return absorb(context, step)
            known = affairs(context)
            self.assertEqual(set(known), original_ids)
            self.assertIn("15:00", known["meeting"]["understanding"])
            self.assertIn("等待地点", known["explanation"]["understanding"])
            reconnect_observations.append(context.text)
            refs = assigned(context)
            return Proposal(result=SubjectRunResult(patch=WorkspacePatch(
                affairs=(revised(known["meeting"], understanding="周五 15:00；地点二楼"),
                         revised(known["explanation"], understanding="周五 15:00；地点二楼；继续保持沉默", status="waiting")),
                activities=(ActivityRecord(context.run_id + "-located", context.run_id,
                    ("meeting", "explanation"), refs, "从持久事务读取既有时间后补入地点"),)), processed_entry_ids=refs))
        runner.adapter = ScenarioAdapter(fresh)
        self.submit(located, "meeting-location")
        await reach(center, clock, lambda: completed_message(center, located) and quiet(center))
        self.assertEqual(len(reconnect_observations), 1)
        self.assertTrue(all("二楼" in affair.understanding for affair in center.workspace.affairs.values()))
        self.assertEqual(speech.starts, 0)
        self.assertEqual(sum(action.draft.capability == "speech.speak" for action in center.workspace.actions.values()), 0)
        self.assertEqual(sum(intent.capability == "clock.now" for intent in center.workspace.requests.values()), 1)

    async def test_S2_input_can_be_absorbed_without_creating_an_affair(self):
        text = "这一条只是补充记录，不需要形成新事项"
        def silent(context, step):
            return Proposal(result=SubjectRunResult(patch=WorkspacePatch(activities=(
                ActivityRecord(context.run_id + "-note", context.run_id,
                               evidence_ids=assigned(context), summary="吸收补充信息，不建立事务"),)),
                processed_entry_ids=assigned(context)))
        center, clock, speech, runner, adapter = await self.make_subject(silent)
        self.submit(text, "note-only")
        await reach(center, clock, lambda: completed_message(center, text) and quiet(center))
        self.assertEqual(len(center.workspace.affairs), 0)
        self.assertGreater(len(center.workspace.activities), 0)
        self.assertEqual(speech.starts, 0)

    async def test_S8_independent_ingress_does_not_invalidate_object_version(self):
        center, clock, speech, runner = await self.prepare_xy()
        barrier = Barrier()
        first_committed = asyncio.Event()
        u2_started = Barrier()
        old_version = center.workspace.affairs["X"].version
        async def modify(context, step):
            texts = [text for _, text in input_texts(context)]
            if "修改 X" in texts:
                known = affairs(context)
                await barrier.wait()
                return Proposal(result=SubjectRunResult(patch=WorkspacePatch(
                    affairs=(revised(known["X"], understanding="独立 U2 收件后成功修改"),),
                    activities=(ActivityRecord(context.run_id + "-modify", context.run_id,
                                              ("X",), assigned(context), "按 X 对象版本提交"),)),
                    processed_entry_ids=assigned(context)))
            if "独立新输入 U2" in texts:
                await u2_started.wait()
            return absorb(context, step)
        runner.adapter = ScenarioAdapter(modify)
        self.submit("修改 X", "modify-x")
        await reach(center, clock, barrier.entered.is_set)
        original_run = center.scheduler.current_run.run_id
        self.submit("独立新输入 U2", "u2")
        await reach(center, clock, lambda: report_entry(center, "独立新输入 U2") is not None)
        u2 = report_entry(center, "独立新输入 U2")
        self.assertFalse(u2.processed)
        self.assertNotIn(u2.entry_id, center.workspace.runs[original_run].assigned_entries)
        barrier.open()
        await reach(center, clock, lambda: completed_message(center, "修改 X"))
        self.assertEqual(center.workspace.affairs["X"].version, old_version + 1)
        self.assertFalse(center.workspace.inbox[u2.entry_id].processed)
        await reach(center, clock, u2_started.entered.is_set)
        u2_started.open()
        await reach(center, clock, lambda: center.workspace.inbox[u2.entry_id].processed and quiet(center))

    async def test_S8_stale_final_commit_is_atomic_and_command_effect_survives(self):
        center, clock, speech, runner = await self.prepare_xy()
        captured = []
        blocked_retry = Barrier()
        def conflict(context, step):
            if not any(text == "制造对象冲突" for _, text in input_texts(context)):
                return absorb(context, step)
            known = affairs(context)
            if not captured:
                captured.append((context.run_id, known["X"]["version"], known["Y"]["version"], assigned(context)))
            if context.run_id != captured[0][0]:
                return Proposal(result=SubjectRunResult(deferred_entries=tuple(
                    (entry_id, "冲突证据已保留，等待新的外部信息") for entry_id in assigned(context)), reason="waiting"))
            if step == 0:
                return Proposal((Command("save_workspace", (WorkspacePatch(
                    affairs=(revised(known["X"], understanding="已生效 X v2 检查点"),),
                    activities=(ActivityRecord("x-checkpoint", context.run_id, ("X",),
                                              assigned(context), "先保存 X 检查点"),)),)),
                    Command("update_attention", ("attention-before-conflict", AttentionPatch(
                        upsert=(AttentionRule("execution.speech", min_interval_ms=100,
                                              min_progress_delta_ms=100),)), 1))))
            feedback = context.data["feedback"]
            self.assertTrue(all(item["status"] == "ok" for item in feedback), feedback)
            return Proposal(result=SubjectRunResult(patch=WorkspacePatch(
                affairs=(revised(known["X"], understanding="不得提交的过期 X"),
                         revised(known["Y"], understanding="不得部分提交的 Y")),
                activities=(ActivityRecord("bad-final", context.run_id, ("X", "Y"),
                                          assigned(context), "过期提案"),)),
                processed_entry_ids=assigned(context)))
        runner.adapter = ScenarioAdapter(conflict)
        self.submit("制造对象冲突", "conflict")
        await reach(center, clock, lambda: bool(captured) and
                    center.workspace.runs[captured[0][0]].status != "active")
        run_id, x_version, y_version, selected = captured[0]
        self.assertEqual(center.workspace.affairs["X"].version, x_version + 1)
        self.assertEqual(center.workspace.affairs["X"].understanding, "已生效 X v2 检查点")
        self.assertEqual(center.workspace.affairs["Y"].version, y_version)
        self.assertEqual(center.workspace.affairs["Y"].understanding, "Y v1")
        self.assertNotIn("bad-final", center.workspace.activities)
        self.assertTrue(all(not center.workspace.inbox[entry_id].processed for entry_id in selected))
        command = center.workspace.commands["attention-before-conflict"]
        self.assertEqual(command.status, "applied")
        self.assertEqual(center.attention.config.version, 2)
        self.assertIn("version_conflict", center.workspace.runs[run_id].end_reason)

    async def test_S8_bounded_context_fixed_pages_refresh_and_expired_cursor(self):
        center, clock, speech, runner = await self.prepare_xy(histories=12, context_bytes=5000)
        snapshots = {}
        cursor_seen = []
        def page(context, step):
            if step == 0 and not any(text == "读取有界历史" for _, text in input_texts(context)):
                return absorb(context, step)
            self.assertLessEqual(context.byte_count, 5000)
            if step == 0:
                self.assertTrue(context.truncated)
                snapshots["initial"] = context.data["workspace"]
                return Proposal((Command("read_workspace", (WorkspaceQuery(("activities",), ("history-11",)),),
                    (("limits", ViewLimits(1, 2500)),)),))
            if step == 1:
                value = context.data["feedback"][0]["value"]
                self.assertEqual(value["items"][0]["record_id"], "history-11")
                self.assertIn("H11", value["items"][0]["value"]["summary"])
                return Proposal((Command("read_workspace", (WorkspaceQuery(("activities",)),),
                    (("limits", ViewLimits(2, 2500)),)),))
            if step == 2:
                first = context.data["feedback"][0]["value"]
                snapshots["first"] = first
                cursor_seen.append(first["cursor"])
                self.assertTrue(first["cursor"])
                return Proposal((Command("save_workspace", (WorkspacePatch(activities=(ActivityRecord(
                    "added-after-view", context.run_id, ("X",), assigned(context), "原固定视图建立之后新增"),)),)),
                    Command("read_workspace", (WorkspaceQuery(("activities",)), first["cursor"], ViewLimits(2, 2500)))))
            if step == 3:
                second = context.data["feedback"][-1]["value"]
                snapshots["second"] = second
                self.assertEqual(second["view_id"], snapshots["first"]["view_id"])
                self.assertEqual(second["total_records"], snapshots["first"]["total_records"])
                self.assertFalse(set(item["record_id"] for item in second["items"]).intersection(
                    item["record_id"] for item in snapshots["first"]["items"]))
                return Proposal((Command("read_workspace", (WorkspaceQuery(("activities",)),),
                    (("limits", ViewLimits(2, 2500)),)),))
            refreshed = context.data["feedback"][0]["value"]
            self.assertNotEqual(refreshed["view_id"], snapshots["first"]["view_id"])
            self.assertEqual(refreshed["total_records"], snapshots["first"]["total_records"] + 1)
            snapshots["refresh"] = refreshed
            return absorb(context, step)
        runner.adapter = ScenarioAdapter(page)
        self.submit("读取有界历史", "history-read")
        await reach(center, clock, lambda: completed_message(center, "读取有界历史") and quiet(center))
        self.assertIn("refresh", snapshots)
        self.assertEqual(sum(key.startswith("history-") for key in center.workspace.activities), 12)
        expired_observed = []
        def expired(context, step):
            if step == 0 and not any(text == "验证旧游标" for _, text in input_texts(context)):
                return absorb(context, step)
            if step == 0:
                return Proposal((Command("read_workspace", (WorkspaceQuery(("activities",)), cursor_seen[0], ViewLimits(2, 2500))),))
            result = context.data["feedback"][0]
            self.assertEqual(result["status"], "error")
            self.assertEqual(result["code"], "view_expired")
            expired_observed.append(result)
            return absorb(context, step)
        runner.adapter = ScenarioAdapter(expired)
        self.submit("验证旧游标", "old-cursor")
        await reach(center, clock, lambda: completed_message(center, "验证旧游标") and quiet(center))
        self.assertEqual(len(expired_observed), 1)


if __name__ == "__main__":
    unittest.main()
