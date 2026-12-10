"""Focused wire-boundary tests; real remote validation has its own opt-in entry."""
import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import unittest

from m_agent.contracts.data import RequestRef, RetrievalArguments, WaitOptions
from m_agent.contracts.subject import ModelContext, Proposal, ReasoningFailure, SubjectRunInput
from m_agent.contracts.workspace import (ActionDraft, ActionRef, RunBudget, RunTrigger,
    WorkspaceError, WorkspaceView)
from m_agent.subject.context import ContextBuilder
from m_agent.subject.llm import LLMReasoningAdapter, ProposalDecoder, WireError
from m_agent.subject.runner import SubjectRunner


def wire(method, **arguments):
    return json.dumps({"commands": [{"method": method, "arguments": arguments}], "result": None})


def source(**options):
    return SubjectRunInput("run-1", "LEASE-DO-NOT-SEND", RunTrigger("chain-1"), ("entry-1",),
        None, WorkspaceView("view", "run-1", (), None, 0, 0), RunBudget(100.0, **options))


class FixedClock:
    def monotonic(self): return 1.0
    def now(self): return datetime(2026, 9, 12, tzinfo=timezone.utc)


class FakeTransport:
    """Only model transport is replaced; the runner still executes services."""
    def __init__(self, *outputs):
        self.outputs = iter(outputs)
        self.messages = []

    async def chat(self, messages, *, json_mode=True):
        self.messages.append(messages)
        value = next(self.outputs)
        if isinstance(value, BaseException):
            raise value
        return value


class DecoderTests(unittest.TestCase):
    def test_nested_patch_and_final_result_are_immutable_typed_records(self):
        proposal = ProposalDecoder().decode(json.dumps({"commands": [{"method": "save_workspace", "arguments": {"patch": {
            "affairs": [{"affair_id": "meeting", "title": "发布会", "expected_version": 3}],
            "activities": [{"activity_id": "run-1-plan", "run_id": "run-1", "affair_ids": ["meeting"], "evidence_ids": ["entry-1"]}],
            "evidence_links": [{"link_id": "run-1-basis", "entry_id": "entry-1", "affair_ids": ["meeting", "notice"]}],
            "expected_versions": [["meeting", 3]],
        }}}], "result": {"processed_entry_ids": ["entry-1"], "reason": "waiting"}}))
        patch = dict(proposal.commands[0].kwargs)["patch"]
        self.assertEqual(patch.affairs[0].expected_version, 3)
        self.assertEqual(patch.activities[0].evidence_ids, ("entry-1",))
        self.assertEqual(patch.expected_versions, (("meeting", 3),))
        self.assertEqual(proposal.result.processed_entry_ids, ("entry-1",))

    def test_prepare_action_routes_only_declared_capability_schema(self):
        decoder = ProposalDecoder()
        proposal = decoder.decode(wire("prepare_action", draft={
            "activity_id": "plan", "action_key": "lookup", "target_subsystem_id": "memory.rag",
            "capability": "rag.retrieve", "arguments": {"query": "无障碍活动场所", "filters": {"source_ids": ["venue-policy"]}},
            "affair_ids": ["meeting"], "expected_versions": [["meeting", 1]],
        }))
        draft = dict(proposal.commands[0].kwargs)["draft"]
        self.assertIsInstance(draft, ActionDraft)
        self.assertIsInstance(draft.arguments, RetrievalArguments)
        self.assertEqual(draft.arguments.filters.source_ids, ("venue-policy",))
        with self.assertRaisesRegex(WireError, "no configured argument schema"):
            decoder.decode(wire("prepare_action", draft={"activity_id": "a", "action_key": "b", "target_subsystem_id": "shell", "capability": "shell.exec", "arguments": {"cmd": "x"}}))

    def test_custom_schema_is_explicit_and_opaque_python_objects_are_forbidden(self):
        @dataclass(frozen=True)
        class ArtifactArguments:
            title: str
            content: str
            filename: str = "brief.md"
        decoder = ProposalDecoder({"artifact.publish": ArtifactArguments})
        draft = dict(decoder.decode(wire("prepare_action", draft={"activity_id": "a", "action_key": "publish", "target_subsystem_id": "execution.artifact", "capability": "artifact.publish", "arguments": {"title": "真实文件", "content": "业务结果"}})).commands[0].kwargs)["draft"]
        self.assertIsInstance(draft.arguments, ArtifactArguments)
        self.assertEqual(draft.arguments.filename, "brief.md")
        self.assertEqual(decoder.wire_reference()["capability_argument_types"], {"artifact.publish": "ArtifactArguments"})
        @dataclass(frozen=True)
        class UnsafeArguments:
            opaque: object
        unsafe = ProposalDecoder({"unsafe": UnsafeArguments})
        with self.assertRaisesRegex(WireError, "opaque objects"):
            unsafe.decode(wire("prepare_action", draft={"activity_id": "a", "action_key": "b", "target_subsystem_id": "c", "capability": "unsafe", "arguments": {"opaque": {"__class__": "str"}}}))

    def test_refs_waits_continuations_and_attention_decode_without_eval(self):
        decoder = ProposalDecoder()
        invoke = decoder.decode(wire("invoke_action", action_ref={"action_id": "known-action"}, wait={"wait_timeout_ms": 0}))
        self.assertEqual(dict(invoke.commands[0].kwargs), {"action_ref": ActionRef("known-action"), "wait": WaitOptions(0)})
        proposal = decoder.decode(wire("request_continuation", spec={"continuation_id": "later", "not_before": 0,
            "any_of": [{"kind": "request_terminal", "ref": {"subsystem_id": "execution.artifact", "instance_id": "i", "request_id": "r"}}]}))
        spec = dict(proposal.commands[0].kwargs)["spec"]
        self.assertIs(type(spec.not_before), float)
        self.assertEqual(spec.any_of[0].ref, RequestRef("execution.artifact", "i", "r"))
        attention = decoder.decode(wire("update_attention", command_id="attn", expected_version=1, patch={"upsert": [{"subsystem_id": "execution.artifact", "expires_at": "2026-09-12T10:00:00Z"}]}))
        self.assertIsNotNone(dict(attention.commands[0].kwargs)["patch"].upsert[0].expires_at.utcoffset())

    def test_rejects_invalid_structure_types_duplicate_keys_and_overbudget_commands(self):
        decoder = ProposalDecoder()
        examples = [
            '{}', '[]', '```json\n{}\n```', '{"result":{},"result":{}}',
            '{"envelope":{"commands":[],"result":{}}}',
            '{"commands":[],"result":{"reason":"invented-success"}}',
            '{"commands":[],"result":{"processed_entry_ids":["a","a"]}}',
            '{"commands":[],"result":{"processed_entry_ids":["a"],"deferred_entries":[["a","later"]]}}',
            wire("commit_run"), wire("get_action", action_ref={"action_id": 3}),
            wire("invoke_action", action_ref={"action_id": "a"}, wait={"wait_timeout_ms": True}),
            wire("save_workspace", patch={"affairs": [{"affair_id": "x", "title": "x", "lease": "fake"}]}),
            wire("request_continuation", spec={"continuation_id": "a", "not_before": float("nan")}),
            '{"commands":[{"method":"read_pss","kwargs":{}}]}',
            '{"result":{"deferred_entries":[["a","\\ud800"]]}}',
        ]
        for text in examples:
            with self.subTest(text=text):
                with self.assertRaises(WireError):
                    decoder.decode(text)
        with self.assertRaises(WireError):
            decoder.decode('{"commands":[{"method":"read_pss"},{"method":"read_pss"}]}', max_commands=1)
        with self.assertRaises(WireError):
            ProposalDecoder(max_response_bytes=1024).decode(json.dumps({"result": {"deferred_entries": [["a", "界" * 600]]}}))
        with self.assertRaises(WireError):
            decoder.decode('[' * 100 + '0' + ']' * 100)

    def test_json_syntax_diagnostic_points_to_location_without_echoing_content(self):
        with self.assertRaises(WireError) as caught:
            ProposalDecoder().decode('{"result": {"reason": "settled", PRIVATE-TEXT}}')
        self.assertIn("line 1, column", str(caught.exception))
        self.assertNotIn("PRIVATE-TEXT", str(caught.exception))


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_runner_repairs_wire_error_through_model_feedback(self):
        client = FakeTransport(wire("commit_run"), wire("read_pss"), '{"result":{"processed_entry_ids":["entry-1"]}}')
        adapter = LLMReasoningAdapter(client)
        called = []
        class Services:
            def read_pss(self):
                called.append("sample")
                return {"frame_id": "actual-frame"}
        result = await SubjectRunner(adapter, clock=FixedClock()).run(source(), Services())
        self.assertEqual(called, ["sample"])
        self.assertEqual(result.processed_entry_ids, ("entry-1",))
        self.assertEqual(adapter.calls, 3)
        self.assertEqual(adapter.failures, 1)
        self.assertEqual(json.loads(client.messages[1][1]["content"])["feedback"][0]["code"], "invalid_model_json")
        self.assertEqual(json.loads(client.messages[2][1]["content"])["feedback"][0]["value"]["frame_id"], "actual-frame")
        self.assertNotIn("LEASE-DO-NOT-SEND", json.dumps(client.messages))
        self.assertTrue(all(len(messages) == 2 for messages in client.messages))

    async def test_service_version_conflict_reaches_real_model_boundary(self):
        client = FakeTransport(wire("save_workspace", patch={}), '{"result":{"deferred_entries":[["entry-1","需要新版本"]],"reason":"waiting"}}')
        class Services:
            def save_workspace(self, patch):
                raise WorkspaceError("version_conflict", "affair version changed")
        result = await SubjectRunner(LLMReasoningAdapter(client), clock=FixedClock()).run(source(), Services())
        self.assertEqual(result.deferred_entries, (("entry-1", "需要新版本"),))
        self.assertEqual(json.loads(client.messages[1][1]["content"])["feedback"][0]["code"], "version_conflict")

    async def test_transport_errors_are_sanitized_and_cancellation_is_not_repaired(self):
        context = ContextBuilder().build(source())
        adapter = LLMReasoningAdapter(FakeTransport(RuntimeError("Authorization: SECRET-KEY")))
        result = await adapter.propose(context, Proposal, source().budget)
        self.assertIsInstance(result, ReasoningFailure)
        self.assertNotIn("SECRET-KEY", result.message)
        self.assertNotIn("SECRET-KEY", json.dumps(list(adapter.events)))
        cancelled = LLMReasoningAdapter(FakeTransport(asyncio.CancelledError()))
        with self.assertRaises(asyncio.CancelledError):
            await cancelled.propose(context, Proposal, source().budget)
        self.assertEqual(cancelled.events[-1]["code"], "cancelled")

    async def test_prompt_and_context_limits_enforced_before_transport(self):
        with self.assertRaisesRegex(ValueError, "prompt budget"):
            LLMReasoningAdapter(FakeTransport(), max_system_bytes=64)
        adapter = LLMReasoningAdapter(FakeTransport())
        result = await adapter.propose(ModelContext("run-1", "界", 1, False), Proposal, source().budget)
        self.assertEqual(result.code, "model_context_budget")
        self.assertEqual(adapter.calls, 0)
        self.assertLessEqual(adapter.system_bytes, 32768)

    async def test_optional_response_diagnostics_are_bounded_copies(self):
        output = '{"result":{"processed_entry_ids":["entry-1"]}}'
        client = FakeTransport(output, output, output)
        adapter = LLMReasoningAdapter(client, record_responses=True, diagnostic_capacity=2)
        context = ContextBuilder().build(source(), step=4)
        for _ in range(3):
            await adapter.propose(context, Proposal, source().budget)
        diagnostics = adapter.diagnostics
        self.assertEqual(len(diagnostics), 2)
        self.assertEqual([event["call"] for event in diagnostics], [2, 3])
        self.assertTrue(all(event["step"] == 4 and event["valid"] for event in diagnostics))
        self.assertEqual(diagnostics[-1]["response"], output)
        diagnostics[-1]["valid"] = False
        self.assertTrue(adapter.diagnostics[-1]["valid"])
        self.assertNotIn("LEASE-DO-NOT-SEND", json.dumps(diagnostics))
        private = LLMReasoningAdapter(FakeTransport(output))
        await private.propose(context, Proposal, source().budget)
        self.assertNotIn("response", private.diagnostics[-1])


if __name__ == "__main__":
    unittest.main()
