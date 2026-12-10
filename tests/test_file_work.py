"""Real bytes, provenance, isolation, capacities and owned operations for file work."""
import asyncio
import hashlib
import json
import os
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from m_agent.contracts.control import CenterConfig
from m_agent.contracts.data import (Accepted, CapabilityRequest, Completed, InputSource,
    Ready, Registered, Rejected, StopOptions, Stopped, UserTextInput)
from m_agent.contracts.interfaces import HostContext
from m_agent.contracts.subject import Command, Proposal, SubjectRunResult
from m_agent.contracts.workspace import ActionDraft, ActionRef, ActivityRecord, WorkspacePatch
from m_agent.control.center import ControlCenter
from m_agent.registry import SubsystemRegistry
from m_agent.subject import SubjectRunner
from m_agent.subsystems.execution.file_work import (FileWorkSubsystem, FileListArguments,
    FileReadArguments, FileInspectCsvArguments, FileWriteArguments, FileMergeArguments,
    FileTransformCsvArguments, register_file_work_schemas)
from m_agent.subsystems.perception.user_text import UserTextSubsystem


async def until(predicate, center=None):
    async def poll():
        while not predicate():
            if center is not None:
                await center.tick()
            await asyncio.sleep(0)
    await asyncio.wait_for(poll(), 5)


class FileWorkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="m-agent-files-")
        self.directory = Path(self.temporary.name) / "repository"
        self.modules = []

    async def asyncTearDown(self):
        for module in self.modules:
            self.assertIsInstance(await module.stop(StopOptions(2000, "cancel")), Stopped)
        self.temporary.cleanup()

    async def start(self, **kwargs):
        module = FileWorkSubsystem(self.directory, **kwargs)
        self.modules.append(module)
        self.assertIsInstance(await module.start(HostContext()), Ready)
        return module

    async def operation(self, module, request):
        reply = module.submit(request)
        self.assertIsInstance(reply, Accepted)
        await until(lambda: module.get_request(reply.receipt.request_ref).value.result_report is not None)
        return reply, module.get_request(reply.receipt.request_ref).value.result_report

    async def direct(self, module, capability, args, request_id="read"):
        reply = await module.call(CapabilityRequest(request_id, capability, args))
        self.assertIsInstance(reply, Completed)
        self.assertEqual(reply.report.payload.outcome, "succeeded")
        return reply.report.payload.value

    async def test_upload_bytes_metadata_and_restart(self):
        module = await self.start()
        data = "真实资料\n保留原始字节。".encode("utf-8")
        file = await module.store_upload("资料.txt", data, "upload-1")
        self.assertEqual(module.read_bytes(file.file_id), data)
        self.assertEqual(file.size_bytes, len(data))
        self.assertEqual(file.sha256, hashlib.sha256(data).hexdigest())
        self.assertEqual(file.origin, "upload")
        self.assertEqual(await module.store_upload("资料.txt", data, "upload-1"), file)
        with self.assertRaisesRegex(ValueError, "different content"):
            await module.store_upload("资料.txt", b"changed", "upload-1")
        self.assertEqual(len(module.files), 1)
        await module.stop(StopOptions(2000))
        reopened = await self.start()
        self.assertEqual(reopened.files, (file,))
        self.assertEqual(reopened.read_bytes(file.file_id), data)
        self.assertNotEqual(reopened.descriptor.instance_id, module.descriptor.instance_id)

    async def test_text_pagination_unicode_and_list(self):
        module = await self.start()
        first = await module.store_upload("一.md", "甲乙丙丁戊".encode())
        second = await module.store_upload("二.txt", b"second")
        listing = await self.direct(module, "file.list", FileListArguments(1))
        self.assertEqual(listing.files, (second,))
        self.assertEqual(listing.total_count, 2)
        self.assertTrue(listing.truncated)
        a = await self.direct(module, "file.read", FileReadArguments(first.file_id, 0, 2), "part-a")
        b = await self.direct(module, "file.read", FileReadArguments(first.file_id, a.next_offset, 3), "part-b")
        self.assertEqual(a.text + b.text, "甲乙丙丁戊")
        self.assertEqual((a.offset, a.next_offset, a.total_chars, a.truncated), (0, 2, 5, True))
        self.assertFalse(b.truncated)

    async def test_write_revision_preserves_original_and_stable_request(self):
        module = await self.start()
        original = await module.store_upload("方案.md", b"original")
        request = CapabilityRequest("revision", "file.write", FileWriteArguments("方案.md", "# 修订\n真实内容", original.file_id))
        reply, report = await self.operation(module, request)
        self.assertEqual(report.payload.outcome, "succeeded")
        result = report.payload.value.file
        self.assertNotEqual(result.file_id, original.file_id)
        self.assertEqual(result.parent_file_id, original.file_id)
        self.assertEqual(result.source_file_ids, (original.file_id,))
        self.assertEqual(module.read_bytes(original.file_id), b"original")
        self.assertEqual(module.read_bytes(result.file_id), "# 修订\n真实内容".encode())
        self.assertEqual(module.submit(request), reply)
        self.assertEqual(module.submit(replace(request, arguments=replace(request.arguments, content="changed"))).error.code, "id_conflict")
        self.assertTrue(report.payload.effects.published)
        self.assertEqual(report.payload.effects.file_id, result.file_id)
        self.assertEqual(report.payload.effects.sha256, result.sha256)
        self.assertEqual(module.cancel(reply.receipt.operation_ref).status, "already_finished")
        self.assertEqual(len(module.files), 2)

    async def test_merge_reads_actual_sources_and_retains_provenance(self):
        module = await self.start()
        one = await module.store_upload("一.txt", "实际第一份".encode())
        two = await module.store_upload("二.txt", "实际第二份".encode())
        _, report = await self.operation(module, CapabilityRequest("merge", "file.merge",
            FileMergeArguments((one.file_id, two.file_id), "合并.md", "\n---\n")))
        self.assertEqual(report.payload.outcome, "succeeded")
        file = report.payload.value.file
        self.assertEqual(file.source_file_ids, (one.file_id, two.file_id))
        self.assertEqual(module.read_bytes(file.file_id).decode(), "实际第一份\n---\n实际第二份")
        self.assertEqual(len(module.files), 3)

    async def test_csv_inspection_and_real_cleaning_exact_counts(self):
        module = await self.start()
        data = '姓名,邮箱,备注\n小林,a@example.test,"含,逗号"\n小林,a@example.test,重复\n,,\n小王,,待补\n'.encode()
        source = await module.store_upload("名单.csv", data)
        before = await self.direct(module, "file.inspect_csv", FileInspectCsvArguments(source.file_id))
        self.assertEqual(before.columns, ("姓名", "邮箱", "备注"))
        self.assertEqual((before.row_count, before.empty_rows, before.missing_cells, before.duplicate_rows), (4, 1, 4, 0))
        _, report = await self.operation(module, CapabilityRequest("clean", "file.transform_csv",
            FileTransformCsvArguments(source.file_id, "清理.csv", ("邮箱",))))
        self.assertEqual(report.payload.outcome, "succeeded")
        value = report.payload.value
        self.assertEqual((value.input_rows, value.output_rows, value.removed_empty_rows, value.removed_duplicate_rows), (4, 2, 1, 1))
        after = await self.direct(module, "file.inspect_csv", FileInspectCsvArguments(value.file.file_id), "after")
        self.assertEqual(after.row_count, 2)
        self.assertEqual(after.missing_cells, 1)
        self.assertEqual(after.sample_rows, (("小林", "a@example.test", "含,逗号"), ("小王", "", "待补")))
        self.assertEqual(module.read_bytes(source.file_id), data)

    async def test_unsupported_files_invalid_paths_and_structures_reject(self):
        module = await self.start()
        for name in ("../a.txt", "C:\\a.txt", "a/b.txt", "CON.md", "a.txt ", "a:ads.txt", "a.pdf", "a.docx", "a.exe"):
            with self.subTest(filename=name), self.assertRaises(ValueError):
                await module.store_upload(name, b"body")
        for name, body in (("binary.txt", b"a\x00b"), ("bad.txt", b"\xff"),
                ("invalid.json", b'{"a":NaN}'), ("invalid.csv", b"a,b\n1,2,3\n"),
                ("duplicate.csv", b"a,a\n1,2\n"), ("missing.csv", b",b\n1,2\n")):
            with self.subTest(filename=name), self.assertRaises(ValueError):
                await module.store_upload(name, body)
        self.assertEqual(module.files, ())
        self.assertEqual(list(self.directory.iterdir()), [])
        reply = await module.call(CapabilityRequest("bad", "file.read", FileReadArguments("../../secret")))
        self.assertIsInstance(reply, Rejected)
        self.assertEqual(module.sample(1).snapshot.domain_state["reserved_files"], 0)

    async def test_tampering_fails_read_merge_and_restart(self):
        module = await self.start()
        source = await module.store_upload("a.txt", b"original")
        path = self.directory / source.file_id / "content"
        path.write_bytes(b"tampered")
        with self.assertRaisesRegex(ValueError, "integrity"):
            module.read_bytes(source.file_id)
        reply = await module.call(CapabilityRequest("read", "file.read", FileReadArguments(source.file_id)))
        self.assertEqual(reply.report.payload.outcome, "failed")
        _, report = await self.operation(module, CapabilityRequest("merge", "file.merge", FileMergeArguments((source.file_id,))))
        self.assertEqual(report.payload.outcome, "failed")
        self.assertFalse(report.payload.effects.published)
        await module.stop(StopOptions(2000))
        reopened = FileWorkSubsystem(self.directory)
        self.modules.append(reopened)
        result = await reopened.start(HostContext())
        self.assertEqual(result.error.code, "initialization_failed")

    async def test_concurrent_upload_capacity_reserved_before_disk_write(self):
        module = await self.start(max_files=1, max_file_bytes=32, max_total_bytes=32)
        entered, release = threading.Event(), threading.Event()
        stage = module._stage
        def held_stage(file, data):
            prepared = stage(file, data)
            entered.set()
            if not release.wait(5):
                raise RuntimeError("Barrier not released")
            return prepared
        with patch.object(module, "_stage", side_effect=held_stage):
            upload = asyncio.create_task(module.store_upload("a.txt", b"one", "stable-upload"))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                again = asyncio.create_task(module.store_upload("a.txt", b"one", "stable-upload"))
                with self.assertRaisesRegex(ValueError, "capacity"):
                    await module.store_upload("b.txt", b"two")
                state = module.sample(1).snapshot.domain_state
                self.assertEqual((state["reserved_files"], state["reserved_bytes"]), (1, 3))
                self.assertEqual(module.files, ())
            finally:
                release.set()
            self.assertEqual(await upload, await again)
        self.assertEqual(len(module.files), 1)
        self.assertEqual(module.sample(1).snapshot.domain_state["reserved_bytes"], 0)

    async def test_cancel_running_operation_waits_for_stage_and_preserves_source(self):
        module = await self.start()
        original = await module.store_upload("a.txt", b"original")
        entered, release = threading.Event(), threading.Event()
        stage = module._stage
        def held_stage(file, data):
            prepared = stage(file, data)
            entered.set()
            if not release.wait(5):
                raise RuntimeError("Barrier not released")
            return prepared
        with patch.object(module, "_stage", side_effect=held_stage):
            receipt = module.submit(CapabilityRequest("edit", "file.write", FileWriteArguments("a.txt", "revision", original.file_id))).receipt
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                cancelled = module.cancel(receipt.operation_ref)
                self.assertEqual(cancelled.status, "accepted")
                self.assertEqual(cancelled.snapshot.request.state, "running")
                self.assertIsNone(cancelled.snapshot.request.result_report)
                self.assertEqual(len(module.files), 1)
            finally:
                release.set()
            await until(lambda: module.get_request(receipt.request_ref).value.result_report is not None)
        report = module.get_request(receipt.request_ref).value.result_report
        self.assertEqual(report.payload.outcome, "cancelled")
        self.assertFalse(report.payload.effects.published)
        self.assertTrue(report.payload.effects.output_stopped_confirmed)
        self.assertEqual(module.read_bytes(original.file_id), b"original")
        self.assertEqual({entry.name for entry in self.directory.iterdir()}, {original.file_id})
        self.assertEqual(module.sample(1).snapshot.domain_state["reserved_files"], 0)

    async def test_unknown_column_and_disk_failure_have_no_new_file(self):
        module = await self.start()
        source = await module.store_upload("a.csv", b"a,b\n1,2\n")
        _, bad_column = await self.operation(module, CapabilityRequest("unknown", "file.transform_csv",
            FileTransformCsvArguments(source.file_id, deduplicate_by=("missing",))))
        self.assertEqual(bad_column.payload.outcome, "failed")
        with patch("m_agent.subsystems.execution.file_work.os.rename", side_effect=OSError("disk unavailable")):
            _, failed = await self.operation(module, CapabilityRequest("disk", "file.write", FileWriteArguments("new.txt", "body")))
        self.assertEqual(failed.payload.outcome, "failed")
        self.assertFalse(failed.payload.effects.published)
        self.assertEqual(module.files, (source,))
        self.assertEqual({entry.name for entry in self.directory.iterdir()}, {source.file_id})

    async def test_hard_link_escape_and_incomplete_bundle_refused(self):
        module = await self.start()
        source = await module.store_upload("a.txt", b"actual")
        outside = Path(self.temporary.name) / "outside.txt"
        os.link(self.directory / source.file_id / "content", outside)
        try:
            with self.assertRaisesRegex(ValueError, "links or reparse"):
                module.read_bytes(source.file_id)
        finally:
            outside.unlink()
        self.assertEqual(module.read_bytes(source.file_id), b"actual")
        await module.stop(StopOptions(2000))
        leftover = self.directory / ".stage-incomplete"
        leftover.mkdir()
        (leftover / "content").write_bytes(b"incomplete")
        reopened = FileWorkSubsystem(self.directory)
        self.modules.append(reopened)
        result = await reopened.start(HostContext())
        self.assertEqual(result.error.code, "initialization_failed")
        self.assertTrue((leftover / "content").exists())
        self.assertTrue((self.directory / source.file_id / "content").exists())

    async def test_queued_cancel_never_writes_and_upload_waiter_loss_keeps_actual_result(self):
        module = await self.start()
        receipt = module.submit(CapabilityRequest("queued", "file.write", FileWriteArguments("a.txt", "never"))).receipt
        cancellation = module.cancel(receipt.operation_ref)
        self.assertEqual(cancellation.snapshot.request.state, "cancelled")
        self.assertFalse(module.files)
        entered, release = threading.Event(), threading.Event()
        stage = module._stage
        def held_stage(file, data):
            prepared = stage(file, data)
            entered.set()
            if not release.wait(5):
                raise RuntimeError("Barrier not released")
            return prepared
        with patch.object(module, "_stage", side_effect=held_stage):
            waiter = asyncio.create_task(module.store_upload("upload.txt", b"actual upload", "lost-waiter"))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                waiter.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await waiter
                self.assertFalse(module.files)
            finally:
                release.set()
            file = await module.store_upload("upload.txt", b"actual upload", "lost-waiter")
        self.assertEqual(module.read_bytes(file.file_id), b"actual upload")
        self.assertEqual(len(module.files), 1)

    async def test_byte_capacity_and_oversized_merge_preserve_originals(self):
        module = await self.start(max_file_bytes=12, max_total_bytes=24)
        source = await module.store_upload("a.txt", b"1234567890")
        with self.assertRaisesRegex(ValueError, "byte limit"):
            await module.store_upload("too-big.txt", b"x" * 13)
        _, report = await self.operation(module, CapabilityRequest("merge-size", "file.merge",
            FileMergeArguments((source.file_id, source.file_id))))
        self.assertEqual(report.payload.outcome, "failed")
        self.assertFalse(report.payload.effects.published)
        self.assertEqual(module.files, (source,))
        await module.store_upload("b.txt", b"abcdefghij")
        with self.assertRaisesRegex(ValueError, "capacity"):
            await module.store_upload("c.txt", b"12345")
        self.assertEqual(len(module.files), 2)

    async def test_real_runner_prepared_intent_reservation_receipt_and_file(self):
        schemas = register_file_work_schemas()
        registry = SubsystemRegistry(schemas)
        source, files = UserTextSubsystem(), FileWorkSubsystem(self.directory, schemas=schemas)
        self.assertIsInstance(registry.register_perception(source), Registered)
        self.assertIsInstance(registry.register_execution(files), Registered)
        errors = []
        class Decisions:
            async def propose(inner, context, output_schema, budget):
                data, feedback = context.data, context.data["feedback"]
                if feedback:
                    errors.extend(item for item in feedback if item["status"] != "ok")
                    if feedback[-1]["method"] == "prepare_action":
                        return Proposal((Command("invoke_action", (ActionRef(feedback[-1]["value"]["action_id"]),)),))
                    return Proposal(result=SubjectRunResult(processed_entry_ids=tuple(data["run"]["assigned_entry_ids"])))
                input_entry = next((item["value"] for item in data["workspace"]["items"] if item["kind"] == "inbox"
                    and item.get("value", {}).get("content", {}).get("kind") == "input.received" and not item["value"]["processed"]), None)
                if input_entry is None:
                    return Proposal(result=SubjectRunResult(processed_entry_ids=tuple(data["run"]["assigned_entry_ids"])))
                entry_id = input_entry["entry_id"]
                return Proposal((Command("save_workspace", (WorkspacePatch(activities=(ActivityRecord("write-file", context.run_id,
                    (), (entry_id,), "保存用户请求的真实文件"),)),)),
                    Command("prepare_action", (ActionDraft("write-file", "write", "execution.files", "file.write",
                        FileWriteArguments("记录.txt", "真正的文件工作输出"), reason="用户请求文件", evidence_ids=(entry_id,)),))))
        center = ControlCenter(registry, {item.subsystem_id: HostContext() for item in registry.list_descriptors()},
            config=CenterConfig(auto_pump=False, rules=()), runner=SubjectRunner(Decisions()))
        observations = []
        submit = files.submit
        def audited(request):
            action = next(action for action in center.workspace.actions.values() if action.request_ref.request_id == request.request_id)
            observations.append((action, center.workspace.requests[action.request_ref], center.workspace.reservations[action.request_ref]))
            return submit(request)
        self.assertEqual((await center.start()).phase, "running")
        try:
            with patch.object(files, "submit", side_effect=audited):
                center.gateway.accept_text(source.descriptor.subsystem_id, UserTextInput("input", "请保存文本", InputSource("test", "files")))
                await until(lambda: bool(files.files) and any(request.result_ref for request in center.workspace.requests.values()
                                                             if request.capability == "file.write"), center)
            self.assertEqual(errors, [])
            self.assertEqual(len(observations), 1)
            action, request, reservation = observations[0]
            self.assertEqual(action.draft.capability, "file.write")
            self.assertEqual(request.dispatch_count, 1)
            self.assertGreaterEqual(reservation.result_bytes, files.limits.max_report_bytes)
            self.assertEqual(len(center.workspace.affairs), 0)
            self.assertEqual(files.read_bytes(files.files[0].file_id).decode(), "真正的文件工作输出")
            self.assertIsNone(center.fault)
        finally:
            self.assertEqual((await center.stop(StopOptions(2000, "cancel"))).phase, "stopped")


if __name__ == "__main__":
    unittest.main()
