"""Real GitHub TTS -> actual MP3 decode -> local ASR through center gateway."""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from m_agent.contracts.control import CenterConfig
from m_agent.contracts.data import CapabilityRequest, StopOptions, WaitOptions
from m_agent.contracts.interfaces import HostContext
from m_agent.contracts.validation import to_data
from m_agent.control.center import ControlCenter
from m_agent.registry import SubsystemRegistry
from m_agent.subsystems.execution.voice import (VoiceSubsystem, VoiceSynthesisArguments,
    VoiceTranscriptionArguments, register_voice_schemas)
from m_agent.voice import VoiceConfig, VoiceService

TEXT = "你好，这是真实语音验证。请记住，会议安排在明天下午三点。"


async def validate(output: Path) -> dict:
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise ValueError("Use an empty validation output directory; previous evidence is preserved")
    service = VoiceService(VoiceConfig.from_project(ROOT), output / "audio")
    schemas = register_voice_schemas()
    registry = SubsystemRegistry(schemas)
    module = VoiceSubsystem(service, schemas=schemas)
    registry.register_execution(module)
    center = ControlCenter(registry, {module.descriptor.subsystem_id: HostContext()},
                           config=CenterConfig(sampling_interval_ms=50, rules=()))
    checks = []
    record = {"checks": checks, "actual_synthesized_text": TEXT, "microphone_tested": False,
              "human_listening_tested": False, "simulated_backend": False, "passed": False}
    def check(name, condition, evidence=None):
        checks.append({"name": name, "passed": bool(condition), "evidence": evidence})
        if not condition:
            raise AssertionError(name)

    async def completed(reference):
        async def wait():
            while True:
                reply = center.gateway.get_request(reference)
                report = reply.subsystem_reply.value.result_report
                if report is not None:
                    return report
                await asyncio.sleep(0.05)
        return await asyncio.wait_for(wait(), 100)

    async def received(reference):
        async def wait():
            while not any(entry.source_ref == reference for entry in center.workspace.inbox.values()):
                await asyncio.sleep(0.01)
        await asyncio.wait_for(wait(), 5)

    try:
        check("center_started", (await center.start()).phase == "running")
        request = CapabilityRequest("real-voice-tts", "voice.synthesize", VoiceSynthesisArguments(TEXT))
        reply = await center.gateway.invoke("execution.voice", request)
        receipt = reply.subsystem_reply.receipt
        repeated = await center.gateway.invoke("execution.voice", request)
        check("stable_request_deduplicated", repeated.request_ref == receipt.request_ref and
              center.workspace.requests[receipt.request_ref].dispatch_count == 1)
        report = await completed(receipt.request_ref)
        record["synthesis_report"] = to_data(report)
        check("actual_tts_succeeded", report.payload.outcome == "succeeded", to_data(report.payload))
        value = report.payload.value
        audio, media = service.read_audio(value.audio_id)
        check("actual_mp3_hash_verified", media == "audio/mpeg" and len(audio) > 1000 and
              hashlib.sha256(audio).hexdigest() == value.sha256,
              {"bytes": len(audio), "sha256": value.sha256, "duration": value.duration_seconds})
        check("tts_has_real_decoded_duration_and_source_text", value.duration_seconds > 1 and value.text == TEXT)
        check("local_completion_does_not_claim_listening_or_remote_stop",
              report.payload.effects.local_stop_confirmed and report.payload.effects.remote_stop_confirmed is None)
        synthesis_job = next(item for item in service.snapshot()["operations"] if item["request_id"] == request.request_id)
        samples_during_tts = sum(item.event == "pss" and synthesis_job["started_monotonic"] < item.monotonic
                                 < synthesis_job["finished_monotonic"] for item in center.trace)
        check("pss_sampled_while_work_progressed", samples_during_tts >= 2, samples_during_tts)
        check("cancel_finished_preserves_effect", center.gateway.cancel(receipt.operation_ref).subsystem_reply.status == "already_finished")
        await received(report.ref)
        check("tts_report_reliably_received", True)
        mp3_path = output / "spoken.mp3"
        wav_path = output / "spoken-16k.wav"
        mp3_path.write_bytes(audio)
        conversion = "import sys,numpy as np,soundfile as sf; a,r=sf.read(sys.argv[1],always_2d=True); a=a.mean(axis=1); n=round(len(a)*16000/r); b=np.interp(np.arange(n)*r/16000,np.arange(len(a)),a); sf.write(sys.argv[2],b,16000,subtype='PCM_16')"
        subprocess.run([str(service.config.python_executable), "-I", "-c", conversion, str(mp3_path), str(wav_path)], check=True)
        uploaded = service.store_wav(wav_path.read_bytes())
        record["uploaded_wav"] = uploaded
        asr_reply = await center.gateway.invoke("execution.voice", CapabilityRequest("real-voice-asr", "voice.transcribe",
            VoiceTranscriptionArguments(uploaded["audio_id"])))
        asr_report = await completed(asr_reply.subsystem_reply.receipt.request_ref)
        record["transcription_report"] = to_data(asr_report)
        check("actual_local_asr_succeeded", asr_report.payload.outcome == "succeeded", to_data(asr_report.payload))
        text = asr_report.payload.value.text
        # SenseVoice use_itn=True intentionally formats spoken numerals as digits.
        normalized = text.replace("3", "三")
        check("asr_recognized_actual_spoken_content", all(term in normalized for term in ("真实语音", "会议", "明天", "三点")), text)
        await received(asr_report.ref)
        check("asr_report_reliably_received", True)
        check("two_real_requests_two_reports", len(center.workspace.requests) == 2 and len(center.workspace.inbox) == 2)
        check("no_simulated_speech_registered", all(d.subsystem_id != "execution.speech" for d in registry.list_descriptors()))
        check("audio_reservations_released", service.snapshot()["reserved_audio_slots"] == 0)
        cancel_reply = await center.gateway.invoke("execution.voice", CapabilityRequest("real-voice-cancel", "voice.transcribe",
            VoiceTranscriptionArguments(uploaded["audio_id"])))
        cancel_receipt = cancel_reply.subsystem_reply.receipt
        async def started_process():
            while True:
                active = [item for item in service.snapshot()["operations"]
                          if item["request_id"] == "real-voice-cancel" and item.get("pid")]
                if active:
                    return active[0]
                await asyncio.sleep(0)
        worker_started = await asyncio.wait_for(started_process(), 5)
        cancellation = center.gateway.cancel(cancel_receipt.operation_ref)
        check("real_worker_cancel_accepted_separately", cancellation.subsystem_reply.status == "accepted"
              and cancellation.subsystem_reply.snapshot.request.result_report is None, worker_started)
        cancelled_report = await completed(cancel_receipt.request_ref)
        record["cancelled_report"] = to_data(cancelled_report)
        check("real_worker_actual_stop_confirmed", cancelled_report.payload.outcome == "cancelled" and
              cancelled_report.payload.effects.local_stop_confirmed and cancelled_report.payload.effects.cancel_requested)
        await received(cancelled_report.ref)
        check("cancellation_report_reliably_received", True)
        record["passed"] = True
    except Exception as exc:
        record["error"] = {"type": type(exc).__name__, "message": str(exc)[:1000]}
    finally:
        stopped = await center.stop(StopOptions(10000, "cancel"))
        record["stop"] = to_data(stopped)
        if stopped.phase != "stopped":
            record["passed"] = False
        record["voice"] = service.snapshot()
        record["trace"] = to_data(center.trace)
        record["requests"] = to_data(tuple(center.workspace.requests.values()))
        record["inbox"] = to_data(tuple(center.workspace.inbox.values()))
        (output / "results.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return record


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default="artifacts/voice/validation")
    args = parser.parse_args()
    start = time.monotonic()
    result = asyncio.run(validate(Path(args.output).resolve()))
    print(json.dumps({"passed": result["passed"], "checks": len(result["checks"]),
                      "seconds": round(time.monotonic() - start, 2), "error": result.get("error")}, ensure_ascii=False))
    raise SystemExit(0 if result["passed"] else 1)


if __name__ == "__main__":
    main()
