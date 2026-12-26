"""Static rule checks enforcing INV-2 (no naked wall-clock reads in core/subsystems)."""
from __future__ import annotations

from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent.parent
BANNED = [
    re.compile(r"\btime\.time\s*\("),
    re.compile(r"\btime\.monotonic\s*\("),
    re.compile(r"\bdatetime\.now\s*\("),
    re.compile(r"\bloop\.time\s*\("),
]


def test_no_naked_clock_reads_in_core_and_subsystems() -> None:
    targets = [ROOT / "src" / "m_agent" / "core", ROOT / "src" / "m_agent" / "subsystems"]
    violations: list[str] = []
    for base in targets:
        for path in base.rglob("*.py"):
            if path.name == "clock_impl.py":
                continue
            text = path.read_text(encoding="utf-8")
            for idx, line in enumerate(text.splitlines(), start=1):
                stripped = line.strip()
                if stripped.startswith("#"):
                    continue
                for pat in BANNED:
                    if pat.search(line):
                        violations.append(f"{path.relative_to(ROOT)}:{idx}: {line.strip()}")
    assert violations == [], "Banned wall-clock reads found:\n" + "\n".join(violations)
