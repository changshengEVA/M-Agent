"""A stateless, explicit demonstration policy, not a natural-language model.

Only the documented demo input starts this workflow. Other information may be
absorbed silently. Every decision is based on the bounded workspace view or a
controlled service result, so replacing this adapter does not lose the affair.
"""

from __future__ import annotations

from m_agent.contracts.data import (RequestRef, RetrievalArguments, RetrievalFilters,
                                   SpeechArguments, TimeArguments, WaitOptions)
from m_agent.contracts.subject import Command, Proposal, ReasoningFailure, SubjectRunResult
from m_agent.contracts.workspace import (ActionDraft, ActionRef, ActivityRecord, AffairWrite,
    ContinuationCondition, ContinuationSpec, EvidenceLink, ViewLimits, WorkspacePatch, WorkspaceQuery)

DEMO_INPUT = "请查询当前 UTC 时间，并根据历史资料口头说明周五会议安排。"
DEMO_MATERIAL = "周五会议安排：15:00 在二楼会议室召开。"


class DemoReasoningAdapter:
    """A deterministic sample workflow implemented solely as subject proposals."""

    @staticmethod
    def _refresh():
        return Proposal((Command("read_workspace", (WorkspaceQuery(
            ("inbox", "affairs", "actions", "activities", "requests", "continuations")),),
            (("limits", ViewLimits(64, 20000)),)),))

    async def propose(self, context, output_schema, budget):
        data = context.data
        feedback = data["feedback"]
        if feedback:
            last = feedback[-1]
            if last["status"] == "error":
                return ReasoningFailure(last["code"], last.get("message") or "Demo command failed", False)
            if last["method"] == "prepare_action":
                return Proposal((Command("invoke_action", (ActionRef(last["value"]["action_id"]), WaitOptions())),))
            if last["method"] in {"save_workspace", "invoke_action", "query_request"}:
                return self._refresh()
        view = (feedback[-1]["value"] if feedback and feedback[-1]["method"] == "read_workspace"
                else data["workspace"])
        items = [item for item in view.get("items", ()) if not item.get("omitted") and item.get("value") is not None]
        entries = [item["value"] for item in items if item["kind"] == "inbox"]
        selected = tuple(dict.fromkeys(tuple(data["run"]["assigned_entry_ids"]) + tuple(
            entry["entry_id"] for entry in entries if entry.get("assigned_run") == context.run_id)))
        source = next((entry for entry in entries if
            entry.get("content", {}).get("kind") == "input.received" and
            entry["content"]["payload"]["input"]["text"] == DEMO_INPUT), None)
        if source is None:
            return Proposal(result=SubjectRunResult(processed_entry_ids=selected))
        affair_id = "demo-" + source["entry_id"][-24:]
        affair = next((item["value"] for item in items
                       if item["kind"] == "affairs" and item["record_id"] == affair_id), None)
        activity_id = affair_id + "-activity"
        if affair is None:
            if source["entry_id"] not in selected:
                return Proposal(result=SubjectRunResult(processed_entry_ids=selected))
            return Proposal((Command("save_workspace", (WorkspacePatch(
                affairs=(AffairWrite(affair_id, "演示：说明会议安排", "已收到明确的示例输入", "完整说出当前 UTC 时间和历史会议安排"),),
                evidence_links=(EvidenceLink(affair_id + "-source", source["entry_id"], (affair_id,)),),
                activities=(ActivityRecord(activity_id, context.run_id, (affair_id,),
                    (source["entry_id"],), "采用演示策略依次查询时间、检索资料并播报"),)),)),))
        if affair["status"] in {"resolved", "abandoned"}:
            return Proposal(result=SubjectRunResult(processed_entry_ids=selected))
        actions = {item["value"]["draft"]["action_key"]: item["value"] for item in items
                   if item["kind"] == "actions" and item["value"]["draft"]["activity_id"] == activity_id}

        def result_for(action):
            ref = action["request_ref"]
            return next((entry for entry in entries if
                entry.get("content", {}).get("request_id") == ref["request_id"] and
                entry["content"].get("subsystem_id") == ref["subsystem_id"] and
                entry["content"].get("instance_id") == ref["instance_id"]), None)

        evidence = [source["entry_id"]]
        completed = {}
        for key, target, capability, arguments in (
            ("time", "execution.time", "clock.now", TimeArguments("UTC")),
            ("memory", "memory.rag", "rag.retrieve", RetrievalArguments("周五会议", top_k=5,
                    filters=RetrievalFilters(source_ids=("demo-agenda",)))),
        ):
            if key not in actions:
                return Proposal((Command("prepare_action", (ActionDraft(activity_id, key, target,
                    capability, arguments, (affair_id,), ((affair_id, affair["version"]),),
                    "取得可保存、可核对的演示依据", tuple(evidence)),)),))
            entry = result_for(actions[key])
            if entry is None:
                return Proposal((Command("query_request", (RequestRef(**actions[key]["request_ref"]),)),))
            payload = entry["content"]["payload"]
            if payload.get("outcome") != "succeeded":
                return ReasoningFailure("demo_dependency_failed", "A required demo query did not succeed", False)
            completed[key] = payload["value"]
            evidence.append(entry["entry_id"])
        candidates = completed["memory"].get("items", [])
        if not candidates:
            return ReasoningFailure("demo_material_missing", "Seed the documented demo-agenda material first", False)
        spoken = "当前 UTC 时间为 " + completed["time"]["instant_utc"] + "。" + candidates[0]["text"]
        if "speech" not in actions:
            return Proposal((Command("prepare_action", (ActionDraft(activity_id, "speech", "execution.speech",
                "speech.speak", SpeechArguments(spoken), (affair_id,), ((affair_id, affair["version"]),),
                "时间与历史资料已分别可靠接收，按示例要求播报", tuple(evidence)),)),))
        speech = actions["speech"]
        terminal = result_for(speech)
        if terminal is not None:
            payload = terminal["content"]["payload"]
            effects = payload.get("effects") or {}
            complete = payload.get("outcome") == "succeeded" and effects.get("playback_completed") is True
            evidence.append(terminal["entry_id"])
            status = "resolved" if complete else "waiting"
            basis = "主体核对时间、历史资料及完整播放证据，示例说明目标已达成" if complete else None
            active = tuple(item["value"]["spec"]["continuation_id"] for item in items
                if item["kind"] == "continuations" and item["value"]["status"] == "active"
                and affair_id in item["value"]["spec"]["affair_ids"])
            return Proposal(result=SubjectRunResult(patch=WorkspacePatch(
                affairs=(AffairWrite(affair_id, affair["title"], spoken, affair["goal"], status,
                                    basis, (), affair["version"]),),
                activities=(ActivityRecord(context.run_id + "-judgment", context.run_id,
                    (affair_id,), tuple(evidence), basis or "播放未完整完成，保留事务等待新的指示"),)),
                processed_entry_ids=selected, cancel_continuation_ids=active,
                reason="settled" if complete else "waiting"))
        continuation = ContinuationSpec(context.run_id + "-speech-terminal", (affair_id,), 0.0,
            (ContinuationCondition("request_terminal", RequestRef(**speech["request_ref"])),),
            "等待实际播放终态后由主体重新判断", data["run"]["trigger"]["chain_id"])
        return Proposal((Command("request_continuation", (continuation,)),), SubjectRunResult(
            patch=WorkspacePatch(affairs=(AffairWrite(affair_id, affair["title"], spoken,
                affair["goal"], "waiting", None, ("尚未确认完整播放",), affair["version"]),),
                activities=(ActivityRecord(context.run_id + "-waiting", context.run_id,
                    (affair_id,), tuple(evidence), "动作已接纳，目标判断等待实际终态"),)),
            processed_entry_ids=selected, continuations=(continuation,), reason="waiting"))
