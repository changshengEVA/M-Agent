"""Bounded owned speech jobs, real audio, explicit local/remote stop evidence."""
from __future__ import annotations

import asyncio
import copy
from dataclasses import dataclass
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import time
from uuid import uuid4
import wave

MODEL_NAME = "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17"
TERMINAL = {"succeeded", "failed", "cancelled"}


@dataclass(frozen=True)
class VoiceConfig:
    python_executable: Path
    model_dir: Path
    voice: str = "zh-CN-XiaoxiaoNeural"
    timeout_seconds: float = 90
    max_operations: int = 64
    max_audio_files: int = 128
    max_audio_bytes: int = 2 * 1024 * 1024
    max_concurrent: int = 2

    @classmethod
    def from_project(cls, project_root: str | Path) -> "VoiceConfig":
        root = Path(project_root).resolve()
        return cls(root / ".venv-voice" / ("Scripts/python.exe" if os.name == "nt" else "bin/python"),
                   root / "artifacts/voice/models" / MODEL_NAME)


class VoiceService:
    def __init__(self, config: VoiceConfig, output_dir: str | Path) -> None:
        if (not 1 <= config.timeout_seconds <= 180 or not 1 <= config.max_operations <= 256
                or not 1 <= config.max_audio_files <= 256 or not 1 <= config.max_concurrent <= 4
                or not 1024 <= config.max_audio_bytes <= 4 * 1024 * 1024):
            raise ValueError("Invalid voice capacity or deadline")
        if config.voice not in {"zh-CN-XiaoxiaoNeural", "zh-CN-YunxiNeural", "en-US-JennyNeural"}:
            raise ValueError("Unsupported configured speech voice")
        self.config = config
        self.output_dir = Path(output_dir).resolve()
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self._operations: dict[str, dict] = {}
        self._requests: dict[str, tuple[str, str]] = {}
        self._audio: dict[str, dict] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._cancel: dict[str, asyncio.Event] = {}
        self._slots = asyncio.Semaphore(config.max_concurrent)
        self._reservations = 0

    def snapshot(self, *, compact: bool = False) -> dict:
        worker_ready = self.config.python_executable.is_file()
        model_ready = all((self.config.model_dir / name).is_file() for name in ("model.int8.onnx", "tokens.txt"))
        operations = list(self._operations.values())
        if compact:
            keys = {"operation_id", "request_id", "kind", "state", "cancel_requested",
                    "local_stop_confirmed", "remote_stop_confirmed", "error"}
            observed = [{key: value for key, value in item.items() if key in keys} for item in operations[-16:]]
        else:
            observed = operations
        return {"tts": {"backend": "edge-tts", "ready": worker_ready, "voice": self.config.voice,
                        "network_required": True, "upstream": "https://github.com/rany2/edge-tts"},
                "asr": {"backend": "sherpa-onnx/SenseVoice", "ready": worker_ready and model_ready,
                        "network_required": False, "upstream": "https://github.com/k2-fsa/sherpa-onnx"},
                "limits": {"recording_seconds": 45, "tts_characters": 2000,
                           "audio_bytes": self.config.max_audio_bytes, "operations": self.config.max_operations,
                           "audio_files": self.config.max_audio_files},
                "audio_count": len(self._audio), "reserved_audio_slots": self._reservations,
                "operation_count": len(operations), "omitted_operations": len(operations) - len(observed),
                "operations": copy.deepcopy(observed)}

    def _capacity(self, count: int = 1) -> None:
        disk_count = sum(1 for p in self.output_dir.iterdir() if p.suffix in {".wav", ".mp3"})
        if max(disk_count, len(self._audio)) + self._reservations + count > self.config.max_audio_files:
            raise ValueError("voice_audio_capacity_exceeded")
        if self.output_dir.resolve() != self.output_dir:
            raise ValueError("voice_output_directory_changed")

    @staticmethod
    def validate_wav(data: bytes) -> dict:
        try:
            with wave.open(io.BytesIO(data), "rb") as audio:
                if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate(), audio.getcomptype()) != (1, 2, 16000, "NONE"):
                    raise ValueError("Expected PCM16 mono WAV at 16000 Hz")
                frames = audio.getnframes()
                if not 1600 <= frames <= 45 * 16000 or len(audio.readframes(frames)) != frames * 2:
                    raise ValueError("Recording must contain 0.1..45 seconds of complete PCM samples")
                return {"duration_seconds": frames / 16000, "sample_rate": 16000, "frames": frames}
        except (wave.Error, EOFError) as exc:
            raise ValueError("Invalid PCM WAV recording") from exc

    def store_wav(self, data: bytes) -> dict:
        if not isinstance(data, bytes) or len(data) > self.config.max_audio_bytes:
            raise ValueError("Recording exceeds voice upload capacity")
        metadata = self.validate_wav(data)
        self._capacity()
        audio_id = uuid4().hex
        target = self.output_dir / f"{audio_id}.wav"
        with target.open("xb") as output:
            output.write(data)
        value = {"audio_id": audio_id, "media_type": "audio/wav", "bytes": len(data),
                 "sha256": hashlib.sha256(data).hexdigest(), **metadata}
        self._audio[audio_id] = {**value, "path": str(target)}
        return copy.deepcopy(value)

    def read_audio(self, audio_id: str) -> tuple[bytes, str]:
        if not isinstance(audio_id, str):
            raise ValueError("Invalid audio identifier")
        record = self._audio.get(audio_id)
        if record is None:
            raise ValueError("Unknown audio identifier")
        target = Path(record["path"])
        if target.resolve().parent != self.output_dir or target.stat().st_size != record["bytes"]:
            raise ValueError("Audio file changed")
        data = target.read_bytes()
        if hashlib.sha256(data).hexdigest() != record["sha256"]:
            raise ValueError("Audio file changed")
        return data, record["media_type"]

    async def submit_synthesis(self, request_id: str, text: str, message_id: str | None = None) -> dict:
        if not isinstance(text, str) or not text.strip() or len(text) > 2000:
            raise ValueError("Speech text must contain 1..2000 characters")
        if message_id is not None and (not isinstance(message_id, str) or len(message_id) > 256):
            raise ValueError("Invalid speech message identifier")
        return self._submit(request_id, "synthesize", {"text": text, "message_id": message_id})

    async def submit_transcription(self, request_id: str, audio_id: str) -> dict:
        if audio_id not in self._audio or self._audio[audio_id]["media_type"] != "audio/wav":
            raise ValueError("Transcription requires a stored PCM WAV audio_id")
        self.read_audio(audio_id)  # Recheck actual bytes before accepting work.
        return self._submit(request_id, "transcribe", {"audio_id": audio_id})

    def _submit(self, request_id: str, kind: str, arguments: dict) -> dict:
        if not isinstance(request_id, str) or not re.fullmatch(r"[\w.-]{1,128}", request_id):
            raise ValueError("Invalid voice request identifier")
        fingerprint = hashlib.sha256(json.dumps([kind, arguments], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        old = self._requests.get(request_id)
        if old:
            if old[0] != fingerprint:
                raise ValueError("voice_request_id_conflict")
            return self.get_operation(old[1])
        if len(self._operations) >= self.config.max_operations:
            raise ValueError("voice_operation_capacity_exceeded")
        if not self.config.python_executable.is_file():
            raise ValueError("Voice dependencies unavailable; run scripts/setup_voice.py")
        if kind == "transcribe" and not self.snapshot()["asr"]["ready"]:
            raise ValueError("SenseVoice model unavailable; run scripts/setup_voice.py")
        if kind == "synthesize":
            self._capacity()
            self._reservations += 1
        operation_id = uuid4().hex
        self._operations[operation_id] = {"operation_id": operation_id, "request_id": request_id,
            "kind": kind, "state": "queued", "created_monotonic": time.monotonic(),
            "cancel_requested": False, "local_stop_confirmed": False,
            "remote_stop_confirmed": None if kind == "synthesize" else True,
            "value": None, "error": None}
        self._requests[request_id] = fingerprint, operation_id
        self._cancel[operation_id] = asyncio.Event()
        self._tasks[operation_id] = asyncio.create_task(self._run(operation_id, arguments))
        return self.get_operation(operation_id)

    def get_operation(self, operation_id: str) -> dict:
        if operation_id not in self._operations:
            raise ValueError("Unknown voice operation")
        return copy.deepcopy(self._operations[operation_id])

    async def wait(self, operation_id: str) -> dict:
        self.get_operation(operation_id)
        await asyncio.shield(self._tasks[operation_id])
        return self.get_operation(operation_id)

    def cancel(self, operation_id: str) -> dict:
        record = self._operations.get(operation_id)
        if record is None:
            raise ValueError("Unknown voice operation")
        status = "already_finished" if record["state"] in TERMINAL else "already_requested" if record["cancel_requested"] else "accepted"
        if status == "accepted":
            record["cancel_requested"] = True
            self._cancel[operation_id].set()
        return {"status": status, "operation": self.get_operation(operation_id)}

    async def close(self) -> None:
        for operation_id in self._operations:
            self.cancel(operation_id)
        if self._tasks:
            await asyncio.gather(*self._tasks.values())

    async def _run(self, operation_id: str, arguments: dict) -> None:
        record = self._operations[operation_id]
        cancel = self._cancel[operation_id]
        process = None
        result_path = self.output_dir / f"{operation_id}.result.json"
        job_path = self.output_dir / f"{operation_id}.job.json"
        output_path = self.output_dir / f"{operation_id}.mp3"
        timed_out = False
        try:
            async with self._slots:
                if cancel.is_set():
                    record["state"] = "cancelled"
                    return
                record["state"] = "running"
                record["started_monotonic"] = time.monotonic()
                job = {"kind": record["kind"], "result": str(result_path), "output": str(output_path),
                       "voice": self.config.voice, "model_dir": str(self.config.model_dir),
                       "max_audio_bytes": self.config.max_audio_bytes}
                if record["kind"] == "synthesize":
                    job["text"] = arguments["text"]
                else:
                    job["input"] = self._audio[arguments["audio_id"]]["path"]
                executable = self.config.python_executable
                venv_root = executable.parent.parent
                config_path = venv_root / "pyvenv.cfg"
                if os.name == "nt" and config_path.is_file():
                    properties = dict(line.split(" = ", 1) for line in config_path.read_text().splitlines()
                                      if " = " in line)
                    base_executable = Path(properties.get("executable", ""))
                    if not base_executable.is_file():
                        raise ValueError("Cannot resolve the voice worker's base interpreter")
                    executable = base_executable
                    job["site_packages"] = str(venv_root / "Lib/site-packages")
                job_path.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
                # The fixed worker has no shell, does not spawn descendants and gets no API secrets.
                environment = {k: v for k, v in os.environ.items() if k.upper() in
                               {"SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP", "LANG", "SSL_CERT_FILE"}}
                process = await asyncio.create_subprocess_exec(str(executable), "-I",
                    str(Path(__file__).with_name("worker.py")), str(job_path),
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                    env=environment, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
                record["pid"] = process.pid
                finished = asyncio.create_task(process.wait())
                cancelled = asyncio.create_task(cancel.wait())
                done, pending = await asyncio.wait((finished, cancelled), timeout=self.config.timeout_seconds,
                                                   return_when=asyncio.FIRST_COMPLETED)
                if finished not in done:
                    timed_out = not cancel.is_set()
                    if process.returncode is None:
                        try:
                            process.terminate()
                        except ProcessLookupError:
                            pass
                    await finished
                cancelled.cancel()
                await asyncio.gather(cancelled, return_exceptions=True)
                record["exit_code"] = process.returncode
                if result_path.is_file() and result_path.stat().st_size <= 32768:
                    result = json.loads(result_path.read_text(encoding="utf-8"))
                    if result.get("ok") is True:
                        value = result["value"]
                        if record["kind"] == "synthesize":
                            if not output_path.is_file() or output_path.stat().st_size > self.config.max_audio_bytes:
                                raise ValueError("speech_output_missing_or_oversize")
                            data = output_path.read_bytes()
                            if len(data) != value["bytes"] or hashlib.sha256(data).hexdigest() != value["sha256"]:
                                raise ValueError("speech_output_verification_failed")
                            value.update(audio_id=operation_id, message_id=arguments["message_id"], text=arguments["text"])
                            self._audio[operation_id] = {**value, "path": str(output_path)}
                        else:
                            value["audio_id"] = arguments["audio_id"]
                        record["value"] = value
                        record["state"] = "succeeded"
                    else:
                        record.update(state="failed", error="voice_provider_" + str(result.get("error", "error"))[:80])
                else:
                    record.update(state="cancelled" if cancel.is_set() else "failed",
                                  error="voice_timeout" if timed_out else None if cancel.is_set() else "voice_worker_failed")
        except Exception as exc:
            record.update(state="failed", error="voice_" + type(exc).__name__)
        finally:
            if process is not None and process.returncode is None:
                process.terminate()
                await process.wait()
            record["local_stop_confirmed"] = process is None or process.returncode is not None
            record["finished_monotonic"] = time.monotonic()
            if record["kind"] == "synthesize":
                self._reservations -= 1
            # Job text and partial files are private transient inputs, not retained history.
            for path in (job_path, result_path, result_path.with_suffix(".partial"), output_path.with_suffix(".partial")):
                path.unlink(missing_ok=True)
            if (output_path.is_file() and operation_id not in self._audio
                    and output_path.stat().st_size <= self.config.max_audio_bytes):
                # An already produced file is preserved as an observable effect even
                # if interruption raced the worker's final metadata publication.
                data = output_path.read_bytes()
                if len(data) <= self.config.max_audio_bytes:
                    value = {"audio_id": operation_id, "media_type": "audio/mpeg", "bytes": len(data),
                             "sha256": hashlib.sha256(data).hexdigest(), "completion_unconfirmed": True}
                    self._audio[operation_id] = {**value, "path": str(output_path)}
                    record["partial_effect"] = value
