"""Convenience launcher for the M-Agent standalone desktop chat window."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from m_agent.__main__ import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main(["chat", *sys.argv[1:]]))
