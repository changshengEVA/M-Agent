"""Reproducible v0 acceptance with UTF-8 logs and per-scenario raw evidence.

Run from any directory: python scripts/validate_v0.py [--scenarios-only]
A skipped, expected-failing or unexpected-success test never counts as passed.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import time
import unittest
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]


def revision_metadata():
    def git(*args):
        result = subprocess.run(["git", "-c", "core.quotepath=false", *args], cwd=ROOT,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
        if result.returncode:
            raise RuntimeError("Cannot record Git revision: " + result.stderr.decode("utf-8", errors="replace"))
        return result.stdout
    digest = hashlib.sha256()
    runtime_digest = hashlib.sha256()
    runtime_files = 0
    paths = []
    for raw in git("ls-files", "--cached", "--others", "--exclude-standard", "-z").split(b"\0"):
        if not raw:
            continue
        path = raw.decode("utf-8")
        if path.startswith(("src/", "tests/", "scripts/", "docs/", "examples/", "config/")) or path in ("README.md", "pyproject.toml"):
            paths.append(path)
    for path in sorted(set(paths)):
        location = ROOT / path
        digest.update(path.encode("utf-8") + b"\0")
        content = location.read_bytes() if location.is_file() else b"<deleted>"
        digest.update(content)
        digest.update(b"\0")
        if path.startswith(("src/", "tests/", "scripts/", "config/")) or path == "pyproject.toml":
            runtime_digest.update(path.encode("utf-8") + b"\0" + content + b"\0")
            runtime_files += 1
    return {"branch": git("branch", "--show-current").decode("utf-8").strip(),
            "head": git("rev-parse", "HEAD").decode("utf-8").strip(),
            "dirty_status": git("status", "--short").decode("utf-8"),
            "tracked_diff_sha256": hashlib.sha256(git("diff", "--binary", "HEAD")).hexdigest(),
            "source_tree_sha256": digest.hexdigest(), "source_files_hashed": len(set(paths)),
            "runtime_tree_sha256": runtime_digest.hexdigest(), "runtime_files_hashed": runtime_files}


class RecordedResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.records = {}
        self.started = {}

    def startTest(self, test):
        self.started[test.id()] = time.perf_counter()
        self.records[test.id()] = {"id": test.id(), "status": "running"}
        super().startTest(test)

    def stopTest(self, test):
        record = self.records[test.id()]
        record["elapsed_seconds"] = round(time.perf_counter() - self.started[test.id()], 6)
        if record["status"] == "running":
            record["status"] = "failed"
            record["detail"] = "Test did not record a successful completion"
        super().stopTest(test)

    def _record(self, test, status, detail=None):
        record = self.records.setdefault(test.id(), {"id": test.id()})
        record["status"] = status
        if detail:
            record["detail"] = detail

    def addSuccess(self, test):
        self._record(test, "passed")
        super().addSuccess(test)

    def addError(self, test, err):
        self._record(test, "error", self._exc_info_to_string(err, test))
        super().addError(test, err)

    def addFailure(self, test, err):
        self._record(test, "failed", self._exc_info_to_string(err, test))
        super().addFailure(test, err)

    def addSkip(self, test, reason):
        self._record(test, "skipped", reason)
        super().addSkip(test, reason)

    def addExpectedFailure(self, test, err):
        self._record(test, "expected_failure", self._exc_info_to_string(err, test))
        super().addExpectedFailure(test, err)

    def addUnexpectedSuccess(self, test):
        self._record(test, "unexpected_success")
        super().addUnexpectedSuccess(test)

    def addSubTest(self, test, subtest, err):
        if err is not None:
            self._record(test, "failed", self._exc_info_to_string(err, subtest))
        self.records[subtest.id()] = {"id": subtest.id(), "status": "passed" if err is None else "failed",
                                     "parent": test.id()}
        super().addSubTest(test, subtest, err)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenarios-only", action="store_true", help="Run S1-S9 and every declared scenario variant")
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts" / "validation",
                        help="Directory containing UTF-8 results.json, tests.log and scenarios/*.json")
    args = parser.parse_args(argv)
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    evidence = output / "scenarios"
    evidence.mkdir(exist_ok=True)
    sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
    os.environ["M_AGENT_VALIDATION_EVIDENCE"] = str(evidence)
    validation_run_id = uuid4().hex
    os.environ["M_AGENT_VALIDATION_RUN_ID"] = validation_run_id
    metadata = revision_metadata()
    started = datetime.now(timezone.utc)
    pattern = "test_integrated*.py" if args.scenarios_only else "test_*.py"
    suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"), pattern=pattern)
    with (output / "tests.log").open("w", encoding="utf-8", newline="\n") as log:
        runner = unittest.TextTestRunner(stream=log, verbosity=2, resultclass=RecordedResult)
        result = runner.run(suite)
    records = list(result.records.values())
    for record in records:
        candidate = evidence / (record["id"].split(".")[-1] + ".json")
        if "test_integrated" in record["id"]:
            evidence_data = json.loads(candidate.read_text(encoding="utf-8")) if candidate.exists() else None
            if evidence_data and evidence_data.get("validation_run_id") == validation_run_id:
                record["evidence"] = str(candidate.relative_to(output)).replace("\\", "/")
            elif record["status"] == "passed":
                record["status"] = "missing_evidence"
                record["detail"] = "No raw scenario evidence was produced by this validation run"
    passed = result.wasSuccessful() and all(record["status"] == "passed" for record in records)
    summary = {"schema": "m-agent-v0-validation-1", "validation_run_id": validation_run_id, "passed": passed,
        "mode": "scenarios" if args.scenarios_only else "full", "started_utc": started.isoformat(),
        "finished_utc": datetime.now(timezone.utc).isoformat(), "python": sys.executable,
        "python_version": platform.python_version(), "platform": platform.platform(),
        "workspace": str(ROOT), "revision": metadata,
        "command": [sys.executable, str(Path(__file__).resolve()), *(argv if argv is not None else sys.argv[1:])],
        "tests_run": result.testsRun, "passed_tests": sum(r["status"] == "passed" and "parent" not in r for r in records),
        "failed_tests": sum(r["status"] != "passed" and "parent" not in r for r in records),
        "scenarios_run": sum("test_integrated" in r["id"] and "parent" not in r for r in records),
        "external_capabilities": {"real_model": "not_run", "real_speech_device": "not_run"},
        "tests": records}
    (output / "results.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{'PASS' if passed else 'FAIL'}: {result.testsRun} tests; "
          f"{summary['scenarios_run']} scenario variants; {summary['failed_tests']} failures/non-passes")
    print(f"Results: {output / 'results.json'}")
    print(f"Log: {output / 'tests.log'}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
