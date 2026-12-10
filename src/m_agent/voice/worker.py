"""Isolated speech worker, launched by absolute path with Python -I.

Only fixed JSON jobs produced by VoiceService are accepted. No project secrets
are passed. A completed result is atomically published before process exit.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys


async def synthesize(job: dict) -> dict:
    import edge_tts
    output = Path(job["output"])
    partial = output.with_suffix(".partial")
    total = 0
    try:
        with partial.open("xb") as handle:
            async for event in edge_tts.Communicate(job["text"], job["voice"],
                                                   connect_timeout=15, receive_timeout=45).stream():
                if event["type"] == "audio":
                    data = event["data"]
                    total += len(data)
                    if total > job["max_audio_bytes"]:
                        raise ValueError("speech_audio_capacity_exceeded")
                    handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if not total:
            raise ValueError("speech_provider_returned_no_audio")
        # Real decoder evidence, not a filename or successful HTTP response alone.
        import soundfile as sf
        metadata = sf.info(str(partial))
        if metadata.frames < 1 or metadata.duration <= 0:
            raise ValueError("speech_audio_invalid")
        partial.replace(output)
        return {"backend": "edge-tts", "voice": job["voice"], "media_type": "audio/mpeg",
                "bytes": total, "sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
                "duration_seconds": metadata.duration, "sample_rate": metadata.samplerate,
                "frames": metadata.frames}
    finally:
        partial.unlink(missing_ok=True)


def transcribe(job: dict) -> dict:
    import sherpa_onnx
    import soundfile as sf
    model = Path(job["model_dir"])
    recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=str(model / "model.int8.onnx"), tokens=str(model / "tokens.txt"),
        num_threads=2, use_itn=True, language="auto", debug=False,
    )
    samples, rate = sf.read(job["input"], dtype="float32", always_2d=True)
    if samples.shape[1] != 1 or len(samples) / rate > 45:
        raise ValueError("speech_input_format_invalid")
    stream = recognizer.create_stream()
    stream.accept_waveform(rate, samples[:, 0])
    recognizer.decode_stream(stream)
    return {"backend": "sherpa-onnx/SenseVoice", "text": stream.result.text[:4000],
            "duration_seconds": len(samples) / rate, "sample_rate": rate,
            "language": getattr(stream.result, "lang", "auto")}


def main() -> None:
    job_path = Path(sys.argv[1])
    job = json.loads(job_path.read_text(encoding="utf-8"))
    # Windows venv python.exe is a redirecting launcher. The service executes
    # the base interpreter directly so the owned PID is the actual worker.
    if job.get("site_packages"):
        sys.path.insert(0, job["site_packages"])
    result_path = Path(job["result"])
    try:
        value = asyncio.run(synthesize(job)) if job["kind"] == "synthesize" else transcribe(job)
        result = {"ok": True, "value": value}
    except Exception as exc:
        # Network exceptions can contain signed upstream URLs. Do not echo them.
        result = {"ok": False, "error": type(exc).__name__}
    partial = result_path.with_suffix(".partial")
    partial.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    partial.replace(result_path)


if __name__ == "__main__":
    main()
