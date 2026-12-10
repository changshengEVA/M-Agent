"""Print registered capabilities without starting subsystems or making tool calls."""

import json
import sys
import argparse

from .bootstrap import build_registry
from .contracts.validation import to_data


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="M-Agent v0 registered capabilities and runtime demonstration")
    parser.add_argument("command", choices=("capabilities", "demo"), nargs="?", default="capabilities")
    args = parser.parse_args()
    if args.command == "demo":
        from .demo import main as demo_main
        demo_main()
        return
    registry = build_registry()
    print(json.dumps(to_data(registry.list_descriptors()), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
