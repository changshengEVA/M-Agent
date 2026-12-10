"""Speech protocol/capacity tests; controlled process replaces only external I/O.

Actual upstream audio and ASR are separately exercised by validate_real_voice.py.
"""
import asyncio
from dataclasses import replace
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import wave

from m_agent.contracts.data import (Accepted, CapabilityRequest, Limits, Ready,
    Rejected, StopOptions, Stopped)
from m_agent.contracts.interfaces import HostContext
from m_agent.subsystems.execution.voice import (VoiceSubsystem, VoiceSynthesisArguments,
                                               VoiceTranscriptionArguments)
from m_agent.voice import VoiceConfig, VoiceService


def wav_bytes(frames=1600, rate=16000, channels=1):
    output = io.BytesIO()
    with wave.open(output, "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\0\0" * frames * channels)
    return output.getvalue()


class ControlledProcess:
    """Actual subprocess API boundary with explicit exit barriers."""
    pid = 12345
    def __init__(self, job):
        self.job = job
        self.returncode = None
        self.exited = asyncio.Event()
        self.terminate_requested = asyncio.Event()

    async def wait(self):
        await self.exited.wait()
        return self.returncode

    def terminate(self):
        self.terminate_requested.set()

    def exit(self, code=0, result=None):
        if result is not None:
            Path(self.job["result"]).write_text(json.dumps(result), encoding="utf-8")
        self.returncode = code
        self.exited.set()


class VoiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="m-agent-voice-")
        self.root = Path(self.temporary.name)
        worker = self.root / "worker-python.exe"
        worker.write_bytes(b"placeholder-for-process-boundary-test")
        models = self.root / "model"
        models.mkdir()
        for name in ("model.int8.onnx", "tokens.txt"):
            (models / name).write_bytes(b"fixture")
        self.config = VoiceConfig(worker, models)
        self.service = VoiceService(self.config, self.root / "audio")
        self.processes = []
        self.launched = asyncio.Event()
        self.calls = []
        self.modules = []

    async def asyncTearDown(self):
        for process in self.processes:
            if process.returncode is None:
                process.exit(-1)
        await self.service.close()
        for module in self.modules:
            self.assertIsInstance(await module.stop(StopOptions(1000, "cancel")), Stopped)
        self.temporary.cleanup()

    async def launch(self, *arguments, **kwargs):
        self.calls.append((arguments, kwargs))
        process = ControlledProcess(json.loads(Path(arguments[-1]).read_text(encoding="utf-8")))
        self.processes.append(process)
        self.launched.set()
        return process

    async def module(self, limits=None):
        module = VoiceSubsystem(self.service, limits=limits)
        self.modules.append(module)
        self.assertIsInstance(await module.start(HostContext()), Ready)
        return module

    def request(self, rid="tts", text="真实语音"):
        return CapabilityRequest(rid, "voice.synthesize", VoiceSynthesisArguments(text))

    async def terminal(self, module, receipt):
        async def wait():
            while True:
                report = module.get_request(receipt.request_ref).value.result_report
                if report is not None:
                    return report
                await asyncio.sleep(0)
        return await asyncio.wait_for(wait(), 2)

    async def test_upload_validates_actual_wave_bounds_and_read_hash(self):
        for invalid in (b"not wav", wav_bytes(frames=1599), wav_bytes(rate=8000),
                        wav_bytes(channels=2), wav_bytes()[:-2], wav_bytes(frames=720001)):
            with self.assertRaises(ValueError):
                self.service.store_wav(invalid)
        data = wav_bytes()
        uploaded = self.service.store_wav(data)
        self.assertEqual(uploaded["duration_seconds"], 0.1)
        self.assertEqual(self.service.read_audio(uploaded["audio_id"]), (data, "audio/wav"))
        path = self.service.output_dir / (uploaded["audio_id"] + ".wav")
        path.write_bytes(b"x" * len(data))
        with self.assertRaisesRegex(ValueError, "changed"):
            self.service.read_audio(uploaded["audio_id"])

    async def test_persistent_audio_capacity_and_snapshot_ownership(self):
        service = VoiceService(replace(self.config, max_audio_files=1), self.service.output_dir)
        service.store_wav(wav_bytes())
        with self.assertRaisesRegex(ValueError, "capacity"):
            service.store_wav(wav_bytes())
        reopened = VoiceService(replace(self.config, max_audio_files=1), self.service.output_dir)
        with self.assertRaisesRegex(ValueError, "capacity"):
            reopened.store_wav(wav_bytes())
        snapshot = service.snapshot()
        snapshot["tts"]["ready"] = False
        self.assertTrue(service.snapshot()["tts"]["ready"])

    async def test_missing_optional_dependencies_explicitly_fail_no_fallback(self):
        service = VoiceService(replace(self.config, python_executable=self.root / "missing.exe"), self.root / "other")
        self.assertFalse(service.snapshot()["tts"]["ready"])
        with self.assertRaisesRegex(ValueError, "setup_voice"):
            await service.submit_synthesis("one", "你好")
        self.assertEqual(service.snapshot()["operations"], [])

    async def test_invalid_public_arguments_rejected_without_effect(self):
        module = await self.module()
        for request in (object(), self.request(text=" "), self.request(text="长" * 2001),
                        CapabilityRequest("asr", "voice.transcribe", VoiceTranscriptionArguments("../escape"))):
            self.assertIsInstance(module.submit(request), Rejected)
        self.assertEqual(self.service.snapshot()["operations"], [])

    async def test_stable_subsystem_request_identity_and_queued_cancel(self):
        module = await self.module()
        request = self.request()
        first = module.submit(request)
        self.assertIsInstance(first, Accepted)
        self.assertEqual(module.submit(request), first)
        self.assertEqual(module.submit(self.request(text="不同内容")).error.code, "id_conflict")
        reply = module.cancel(first.receipt.operation_ref)
        self.assertEqual(reply.status, "accepted")
        report = await self.terminal(module, first.receipt)
        self.assertEqual(report.payload.outcome, "cancelled")
        self.assertTrue(report.payload.effects.local_stop_confirmed)
        self.assertFalse(report.payload.effects.audio_produced)
        self.assertEqual(self.service.snapshot()["operations"], [])

    async def test_actual_stop_waits_for_process_exit_not_cancel_acceptance(self):
        module = await self.module()
        with patch("m_agent.voice.service.asyncio.create_subprocess_exec", side_effect=self.launch):
            receipt = module.submit(self.request()).receipt
            await self.launched.wait()
            process = self.processes[0]
            reply = module.cancel(receipt.operation_ref)
            self.assertEqual(reply.status, "accepted")
            self.assertIsNone(reply.snapshot.request.result_report)
            await process.terminate_requested.wait()
            operation = self.service.snapshot()["operations"][0]
            self.assertFalse(operation["local_stop_confirmed"])
            self.assertEqual(operation["state"], "running")
            process.exit(-15)
            report = await self.terminal(module, receipt)
        self.assertEqual(report.payload.outcome, "cancelled")
        self.assertTrue(report.payload.effects.local_stop_confirmed)
        self.assertIsNone(report.payload.effects.remote_stop_confirmed)
        self.assertEqual(self.service.snapshot()["reserved_audio_slots"], 0)

    async def test_waiter_cancel_preserves_owned_process_and_existing_output(self):
        with patch("m_agent.voice.service.asyncio.create_subprocess_exec", side_effect=self.launch):
            operation = await self.service.submit_synthesis("one", "你好", "assistant-message")
            self.assertEqual((await self.service.submit_synthesis("one", "你好", "assistant-message"))["operation_id"], operation["operation_id"])
            with self.assertRaisesRegex(ValueError, "conflict"):
                await self.service.submit_synthesis("one", "改变内容")
            waiter = asyncio.create_task(self.service.wait(operation["operation_id"]))
            await self.launched.wait()
            waiter.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await waiter
            process = self.processes[0]
            self.assertFalse(process.terminate_requested.is_set())
            data = b"controlled-external-audio"
            Path(process.job["output"]).write_bytes(data)
            process.exit(result={"ok": True, "value": {"backend": "edge-tts", "bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(), "media_type": "audio/mpeg", "duration_seconds": 1.0}})
            finished = await self.service.wait(operation["operation_id"])
        self.assertEqual(finished["state"], "succeeded")
        self.assertEqual(finished["value"]["message_id"], "assistant-message")
        self.assertEqual(finished["value"]["text"], "你好")
        self.assertEqual(self.service.cancel(operation["operation_id"])["status"], "already_finished")
        self.assertEqual(self.service.read_audio(finished["value"]["audio_id"])[0], data)
        self.assertEqual(len(self.calls), 1)
        self.assertNotIn("shell", self.calls[0][1])
        self.assertTrue(all("KEY" not in key.upper() for key in self.calls[0][1]["env"]))

    async def test_produced_audio_survives_interrupted_metadata_publication(self):
        with patch("m_agent.voice.service.asyncio.create_subprocess_exec", side_effect=self.launch):
            operation = await self.service.submit_synthesis("one", "你好")
            await self.launched.wait()
            process = self.processes[0]
            data = b"external-audio-already-produced"
            Path(process.job["output"]).write_bytes(data)
            self.service.cancel(operation["operation_id"])
            await process.terminate_requested.wait()
            process.exit(-15)
            result = await self.service.wait(operation["operation_id"])
        self.assertEqual(result["state"], "cancelled")
        self.assertTrue(result["partial_effect"]["completion_unconfirmed"])
        self.assertEqual(self.service.read_audio(result["partial_effect"]["audio_id"])[0], data)

    async def test_audio_reservation_blocks_competing_upload_before_dispatch(self):
        service = VoiceService(replace(self.config, max_audio_files=1), self.service.output_dir)
        with patch("m_agent.voice.service.asyncio.create_subprocess_exec", side_effect=self.launch):
            operation = await service.submit_synthesis("one", "你好")
            self.assertEqual(service.snapshot()["reserved_audio_slots"], 1)
            with self.assertRaisesRegex(ValueError, "capacity"):
                service.store_wav(wav_bytes())
            await self.launched.wait()
            self.processes[0].exit(result={"ok": False, "error": "ProviderUnavailable"})
            result = await service.wait(operation["operation_id"])
            self.assertEqual(result["state"], "failed")
            self.assertEqual(result["error"], "voice_provider_ProviderUnavailable")
        self.assertEqual(service.snapshot()["reserved_audio_slots"], 0)
        service.store_wav(wav_bytes())

    async def test_transcription_uses_actual_stored_identifier_and_no_chat_submission(self):
        module = await self.module(limits=Limits(max_pending_reports=1))
        uploaded = self.service.store_wav(wav_bytes())
        with patch("m_agent.voice.service.asyncio.create_subprocess_exec", side_effect=self.launch):
            receipt = module.submit(CapabilityRequest("asr", "voice.transcribe",
                VoiceTranscriptionArguments(uploaded["audio_id"]))).receipt
            self.assertEqual(module.submit(self.request()).error.code, "capacity_exceeded")
            await self.launched.wait()
            self.processes[0].exit(result={"ok": True, "value": {"backend": "sherpa-onnx/SenseVoice",
                "text": "外部识别结果", "duration_seconds": 0.1, "sample_rate": 16000}})
            report = await self.terminal(module, receipt)
        self.assertEqual(report.payload.value.text, "外部识别结果")
        self.assertEqual(report.payload.value.audio_id, uploaded["audio_id"])
        self.assertTrue(report.payload.effects.transcription_produced)
        self.assertEqual(len(module.sample(1).reports), 1)
        self.assertEqual(module.ack_reports((report.ref,)).items[0].status, "acked")
        self.assertEqual(module.get_request(receipt.request_ref).value.result_report, report)

    async def test_pss_domain_is_compact_with_explicit_omissions(self):
        module = await self.module()
        for index in range(20):
            operation = await self.service.submit_synthesis(str(index), "长语音原文" * 100)
            self.service.cancel(operation["operation_id"])
        await self.service.close()
        domain = module.sample(1).snapshot.domain_state
        self.assertEqual(domain["operation_count"], 20)
        self.assertEqual(domain["omitted_operations"], 4)
        self.assertEqual(len(domain["operations"]), 16)
        self.assertTrue(all("value" not in item and "text" not in item for item in domain["operations"]))
        self.assertLess(len(json.dumps(domain).encode()), 10000)


if __name__ == "__main__":
    unittest.main()
