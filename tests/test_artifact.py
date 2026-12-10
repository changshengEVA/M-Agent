"""Real filesystem effects and bounded protocol admission for file delivery."""

import asyncio
import hashlib
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from m_agent.contracts.control import CenterConfig
from m_agent.contracts.data import (Accepted, CapabilityRequest, Completed, InputSource, Limits,
    Ready, Registered, Rejected, StopOptions, Stopped, UserTextInput, WaitOptions)
from m_agent.contracts.validation import encode
from m_agent.contracts.interfaces import HostContext
from m_agent.contracts.subject import Command, Proposal, SubjectRunResult
from m_agent.contracts.workspace import (ActionDraft, ActionRef, ActivityRecord,
    AffairWrite, WorkspacePatch)
from m_agent.control.center import ControlCenter
from m_agent.registry import SubsystemRegistry
from m_agent.subject import SubjectRunner
from m_agent.subsystems.execution.artifact import (ArtifactArguments, ArtifactReadArguments,
    ArtifactSubsystem, register_artifact_schemas)
from m_agent.subsystems.perception.user_text import UserTextSubsystem


async def until(predicate, center=None):
    async def poll():
        while not predicate():
            if center is not None:
                await center.tick()
            await asyncio.sleep(0)
    await asyncio.wait_for(poll(), 5)


class ArtifactTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="m-agent-artifact-")
        self.output = Path(self.directory.name)
        self.instances = []

    async def asyncTearDown(self):
        for module in self.instances:
            self.assertIsInstance(await module.stop(StopOptions(2000, "cancel")), Stopped)
        self.directory.cleanup()

    async def start(self, module=None):
        module = module or ArtifactSubsystem(self.output)
        self.instances.append(module)
        self.assertIsInstance(await module.start(HostContext()), Ready)
        return module

    def request(self, rid="one", **kwargs):
        return CapabilityRequest(rid, "artifact.publish",
            ArtifactArguments(**{"title": "实际文件交付", "content": "# 简报\n\n真实 UTF-8 文本。\n", **kwargs}))

    async def result(self, module, receipt):
        await until(lambda: module.get_request(receipt.request_ref).value.result_report is not None)
        return module.get_request(receipt.request_ref).value.result_report

    async def test_real_utf8_file_operation_and_retained_identity(self):
        module = await self.start()
        request = self.request(filename="简报.md")
        reply = module.submit(request)
        self.assertIsInstance(reply, Accepted)
        self.assertEqual(module.get_operation(reply.receipt.operation_ref).value.request.state, "queued")
        self.assertEqual(list(self.output.iterdir()), [])
        self.assertEqual(module.submit(request), reply)
        report = await self.result(module, reply.receipt)
        self.assertEqual(report.kind, "operation.finished")
        self.assertEqual(report.operation_id, reply.receipt.operation_ref.operation_id)
        self.assertEqual(report.payload.outcome, "succeeded")
        value = report.payload.value
        actual = Path(value.path).read_bytes()
        self.assertEqual(actual, request.arguments.content.encode("utf-8"))
        self.assertEqual(value.bytes_written, len(actual))
        self.assertEqual(value.sha256, hashlib.sha256(actual).hexdigest())
        self.assertTrue(report.payload.effects.published)
        self.assertEqual(Path(value.path).parent, self.output.resolve())
        self.assertEqual(module.artifacts, (value,))
        self.assertEqual(module.submit(replace(request, arguments=replace(request.arguments, content="changed"))).error.code,
                         "id_conflict")
        self.assertEqual(module.cancel(reply.receipt.operation_ref).status, "already_finished")
        self.assertTrue(Path(value.path).exists())
        module.ack_reports((report.ref,))
        await module.stop(StopOptions(1000))
        self.assertEqual(module.submit(request), reply)
        self.assertEqual(module.get_request(reply.receipt.request_ref).value.result_report, report)
        self.assertEqual(len(list(self.output.iterdir())), 1)

    async def test_invalid_paths_and_size_rejected_before_admission(self):
        module = await self.start(ArtifactSubsystem(self.output, max_content_bytes=100))
        for name in ("../escape.md", "..\\escape.md", "C:\\escape.md", "/tmp/a.md", "CON.md",
                     "a.md ", "a.txt", "a:stream.md", ".hidden.md", "a\x00.md"):
            with self.subTest(name=name):
                result = module.submit(self.request(filename=name))
                self.assertIsInstance(result, Rejected)
                self.assertEqual(result.error.code, "invalid_argument")
        self.assertEqual(module.submit(self.request(content="界" * 34)).error.code, "invalid_argument")
        self.assertEqual(module.submit(replace(self.request(), arguments={})).error.code, "invalid_argument")
        self.assertFalse(module.sample(1).reports)
        self.assertFalse(list(self.output.iterdir()))

    async def test_queued_cancel_creates_no_file(self):
        module = await self.start()
        receipt = module.submit(self.request()).receipt
        reply = module.cancel(receipt.operation_ref)
        self.assertEqual(reply.status, "accepted")
        self.assertEqual(reply.snapshot.request.state, "cancelled")
        report = await self.result(module, receipt)
        self.assertFalse(report.payload.effects.published)
        self.assertTrue(report.payload.effects.output_stopped_confirmed)
        self.assertTrue(report.payload.effects.cancel_requested)
        self.assertFalse(list(self.output.iterdir()))

    async def test_cancel_during_real_disk_stage_waits_for_owned_work(self):
        module = await self.start()
        entered, release = threading.Event(), threading.Event()
        stage = module._stage
        def held_stage(data):
            prepared = stage(data)
            entered.set()
            if not release.wait(5):
                raise RuntimeError("Test barrier was not released")
            return prepared
        with patch.object(module, "_stage", side_effect=held_stage):
            receipt = module.submit(self.request()).receipt
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                reply = module.cancel(receipt.operation_ref)
                self.assertEqual(reply.status, "accepted")
                self.assertEqual(reply.snapshot.request.state, "running")
                self.assertIsNone(reply.snapshot.request.result_report)
                self.assertEqual(module.cancel(receipt.operation_ref).status, "already_requested")
                self.assertEqual(len(list(self.output.glob("*.md"))), 0)
            finally:
                release.set()
            report = await self.result(module, receipt)
        self.assertEqual(report.payload.outcome, "cancelled")
        self.assertTrue(report.payload.effects.output_stopped_confirmed)
        self.assertFalse(report.payload.effects.published)
        self.assertEqual(list(self.output.iterdir()), [])

    async def test_disk_failure_reports_no_publication_and_cleans_staging(self):
        module = await self.start()
        with patch("m_agent.subsystems.execution.artifact.os.link", side_effect=OSError("disk unavailable")):
            receipt = module.submit(self.request()).receipt
            report = await self.result(module, receipt)
        self.assertEqual(report.payload.outcome, "failed")
        self.assertEqual(report.payload.failure.code, "artifact_write_failed")
        self.assertFalse(report.payload.effects.published)
        self.assertFalse(module.artifacts)
        self.assertEqual(list(self.output.iterdir()), [])

    async def test_capacity_reserved_at_acceptance_and_distinct_filenames_do_not_overwrite(self):
        module = await self.start(ArtifactSubsystem(self.output, limits=Limits(max_pending_reports=1)))
        first = module.submit(self.request()).receipt
        self.assertEqual(module.submit(self.request("two")).error.code, "capacity_exceeded")
        first_report = await self.result(module, first)
        module.ack_reports((first_report.ref,))
        second_report = await self.result(module, module.submit(self.request("two")).receipt)
        self.assertNotEqual(first_report.payload.value.path, second_report.payload.value.path)
        self.assertEqual(len(list(self.output.glob("*.md"))), 2)

    async def test_read_paged_actual_and_tampered_through_center_gateway(self):
        schemas = register_artifact_schemas()
        registry = SubsystemRegistry(schemas)
        module = ArtifactSubsystem(self.output, schemas=schemas)
        registry.register_execution(module)
        center = ControlCenter(registry, {module.descriptor.subsystem_id: HostContext()},
                               config=CenterConfig(auto_pump=False, rules=()))
        self.assertEqual((await center.start()).phase, "running")
        try:
            content = "# 已交付文件\n\n第一段中文。\nSecond paragraph.\n"
            submitted = await center.gateway.invoke(module.descriptor.subsystem_id, self.request(content=content))
            published = await self.result(module, submitted.subsystem_reply.receipt)
            artifact = published.payload.value
            offset, pages, first_request, first_report = 0, [], None, None
            while offset < len(content):
                request = CapabilityRequest(f"page-{offset}", "artifact.read",
                    ArtifactReadArguments(artifact.artifact_id, offset, 7))
                reply = await center.gateway.invoke(module.descriptor.subsystem_id, request, WaitOptions(1000))
                self.assertIsInstance(reply.subsystem_reply, Completed)
                report = reply.subsystem_reply.report
                self.assertEqual(report.payload.outcome, "succeeded")
                value = report.payload.value
                self.assertEqual(value.file, artifact)
                self.assertEqual(value.offset, offset)
                self.assertEqual(value.total_chars, len(content))
                self.assertGreater(value.next_offset, offset)
                self.assertEqual(value.truncated, value.next_offset < len(content))
                pages.append(value.text)
                offset = value.next_offset
                if first_request is None:
                    first_request, first_report = request, report
            self.assertEqual("".join(pages), content)
            target = Path(artifact.path)
            target.write_bytes(b"x" * artifact.bytes_written)
            changed = await center.gateway.invoke(module.descriptor.subsystem_id,
                CapabilityRequest("changed-read", "artifact.read", ArtifactReadArguments(artifact.artifact_id)), WaitOptions(1000))
            self.assertEqual(changed.subsystem_reply.report.payload.outcome, "failed")
            self.assertIn("changed", changed.subsystem_reply.report.payload.failure.message)
            # A replay refers to the original observation; it is not a new read.
            replay = await center.gateway.invoke(module.descriptor.subsystem_id, first_request, WaitOptions(1000))
            replay_report = getattr(replay.subsystem_reply, "report", None)
            if replay_report is None:
                replay_report = replay.subsystem_reply.value.result_report
            self.assertEqual(replay_report, first_report)
            for invalid in ("../secret", "f" * 32):
                reply = await center.gateway.invoke(module.descriptor.subsystem_id,
                    CapabilityRequest("invalid-" + str(len(invalid)), "artifact.read", ArtifactReadArguments(invalid)), WaitOptions(1000))
                self.assertIsInstance(reply.subsystem_reply, Rejected)
            self.assertEqual(len(module.artifacts), 1)
        finally:
            self.assertEqual((await center.stop(StopOptions(2000, "cancel"))).phase, "stopped")

    async def test_read_escaped_control_characters_fit_actual_report_budget(self):
        module = await self.start()
        content = "begin" + "\x01" * 12000 + "end"
        report = await self.result(module, module.submit(self.request(content=content)).receipt)
        artifact_id = report.payload.value.artifact_id
        reply = await module.call(CapabilityRequest("escaped-page", "artifact.read", ArtifactReadArguments(artifact_id)), WaitOptions(1000))
        self.assertIsInstance(reply, Completed)
        self.assertEqual(reply.report.payload.outcome, "succeeded")
        page = reply.report.payload.value
        self.assertTrue(page.truncated)
        self.assertEqual(page.text, content[:page.next_offset])
        self.assertLessEqual(len(encode(reply.report)), module.limits.max_report_bytes)
        self.assertLess(page.next_offset, 12000)

    async def test_real_runner_prepares_workspace_and_reservation_before_dispatch(self):
        schemas = register_artifact_schemas()
        registry = SubsystemRegistry(schemas)
        source = UserTextSubsystem()
        artifact = ArtifactSubsystem(self.output, schemas=schemas)
        self.assertIsInstance(registry.register_perception(source), Registered)
        self.assertIsInstance(registry.register_execution(artifact), Registered)
        command_errors = []
        class DecisionAdapter:
            async def propose(inner, context, output_schema, budget):
                data = context.data
                feedback = data["feedback"]
                if feedback:
                    command_errors.extend(item for item in feedback if item["status"] != "ok")
                    if feedback[-1]["method"] == "prepare_action":
                        return Proposal((Command("invoke_action", (ActionRef(feedback[-1]["value"]["action_id"]),)),))
                    return Proposal(result=SubjectRunResult(processed_entry_ids=tuple(data["run"]["assigned_entry_ids"])))
                source_entry = next((item["value"] for item in data["workspace"]["items"]
                    if item["kind"] == "inbox" and item.get("value", {}).get("content", {}).get("kind") == "input.received"), None)
                if source_entry is None or source_entry["processed"]:
                    return Proposal(result=SubjectRunResult(processed_entry_ids=tuple(data["run"]["assigned_entry_ids"])))
                entry_id = source_entry["entry_id"]
                return Proposal((Command("save_workspace", (WorkspacePatch(
                    affairs=(AffairWrite("delivery", "真实文件交付"),),
                    activities=(ActivityRecord("publish", context.run_id, ("delivery",), (entry_id,), "保存真实文件"),)),)),
                    Command("prepare_action", (ActionDraft("publish", "markdown", "execution.artifact",
                        "artifact.publish", ArtifactArguments("简报", "# 实际生成\n执行证据"),
                        ("delivery",), (("delivery", 1),), "用户请求文件", (entry_id,)),))))
        runner = SubjectRunner(DecisionAdapter())
        center = ControlCenter(registry, {item.subsystem_id: HostContext() for item in registry.list_descriptors()},
                               config=CenterConfig(auto_pump=False, rules=()), runner=runner)
        observed = []
        submit = artifact.submit
        def audit_submit(request):
            action = next(value for value in center.workspace.actions.values()
                          if value.request_ref.request_id == request.request_id)
            observed.append((action, center.workspace.requests[action.request_ref],
                             center.workspace.reservations[action.request_ref]))
            return submit(request)
        self.assertEqual((await center.start()).phase, "running")
        try:
            with patch.object(artifact, "submit", side_effect=audit_submit):
                center.gateway.accept_text(source.descriptor.subsystem_id,
                    UserTextInput("deliver", "请生成实际文件", InputSource("test", "artifact")))
                await until(lambda: bool(artifact.artifacts) and any(intent.result_ref is not None
                    for intent in center.workspace.requests.values() if intent.capability == "artifact.publish"), center)
            self.assertEqual(command_errors, [])
            self.assertEqual(len(observed), 1)
            action, intent, reservation = observed[0]
            self.assertEqual(action.draft.expected_versions, (("delivery", 1),))
            self.assertGreaterEqual(reservation.result_bytes, artifact.limits.max_report_bytes)
            self.assertEqual(intent.dispatch_count, 1)
            self.assertEqual(Path(artifact.artifacts[0].path).read_text(encoding="utf-8"), "# 实际生成\n执行证据")
            self.assertEqual(len(center.workspace.actions), 1)
            self.assertIsNone(center.fault)
        finally:
            self.assertEqual((await center.stop(StopOptions(2000, "cancel"))).phase, "stopped")


if __name__ == "__main__":
    unittest.main()
