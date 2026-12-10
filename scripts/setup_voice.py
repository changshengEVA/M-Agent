"""Install isolated real speech dependencies and checksum-verified SenseVoice."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import urllib.request
import venv

ROOT = Path(__file__).resolve().parents[1]
NAME = "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17"
URL = f"https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/{NAME}.tar.bz2"
SHA256 = "7d1efa2138a65b0b488df37f8b89e3d91a60676e416f515b952358d83dfd347e"
SIZE = 163002883


def main() -> None:
    target = ROOT / ".venv-voice"
    python = target / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if not python.is_file():
        venv.EnvBuilder(with_pip=True).create(target)
    subprocess.run([str(python), "-m", "pip", "install", "--no-cache-dir", "--index-url",
                    "https://pypi.org/simple", "-r", str(ROOT / "config/voice-requirements.txt")], check=True)
    base = ROOT / "artifacts/voice/models"
    base.mkdir(parents=True, exist_ok=True)
    archive = base / (NAME + ".tar.bz2")
    if not archive.is_file() or hashlib.sha256(archive.read_bytes()).hexdigest() != SHA256:
        partial = archive.with_suffix(".download")
        digest = hashlib.sha256()
        size = 0
        with urllib.request.urlopen(URL, timeout=60) as response, partial.open("wb") as output:
            while chunk := response.read(1024 * 1024):
                size += len(chunk)
                if size > SIZE:
                    raise ValueError("Model download exceeded the upstream verified size")
                digest.update(chunk)
                output.write(chunk)
        if size != SIZE or digest.hexdigest() != SHA256:
            raise ValueError("Model download did not match the GitHub release SHA256")
        partial.replace(archive)
    # Extract only regular files under exactly this known directory. No code is run.
    with tarfile.open(archive, "r:bz2") as package:
        members = package.getmembers()
        if sum(m.size for m in members) > 260 * 1024 * 1024:
            raise ValueError("Model archive expansion exceeds 260 MiB")
        for member in members:
            destination = (base / member.name).resolve()
            if not destination.is_relative_to(base / NAME) or not (member.isdir() or member.isfile()):
                raise ValueError("Unexpected archive member")
        for member in members:
            destination = (base / member.name).resolve()
            if member.isdir():
                destination.mkdir(parents=True, exist_ok=True)
            else:
                destination.parent.mkdir(parents=True, exist_ok=True)
                with package.extractfile(member) as source, destination.open("wb") as output:
                    while chunk := source.read(1024 * 1024):
                        output.write(chunk)
    subprocess.run([str(python), "-m", "pip", "check"], check=True)
    versions = subprocess.check_output([str(python), "-m", "pip", "freeze"], text=True).splitlines()
    record = {"python": str(python), "model_dir": str(base / NAME), "archive_url": URL,
              "archive_bytes": SIZE, "archive_sha256": SHA256, "dependencies": versions,
              "files": {p.name: {"bytes": p.stat().st_size,
                         "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
                        for p in (base / NAME).iterdir() if p.is_file()}}
    (ROOT / "artifacts/voice/setup.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"ready": True, "model_dir": record["model_dir"], "archive_sha256": SHA256}))


if __name__ == "__main__":
    main()
