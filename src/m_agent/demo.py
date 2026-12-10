"""Run input -> time and RAG queries -> simulated speech -> subject judgment.

Run from the project root after installing the package:
    python -m m_agent demo
The JSON explicitly separates operation evidence from the affair judgment.
"""

from __future__ import annotations

import asyncio
import json
import sys

from m_agent.bootstrap import build_center
from m_agent.contracts.data import (Accepted, CapabilityRequest, Completed, InputSource,
    MemoryMaterial, MemoryWriteArguments, SourceRef, StopOptions, UserTextInput)
from m_agent.contracts.validation import to_data
from m_agent.subject.demo import DEMO_INPUT, DEMO_MATERIAL


async def run_demo():
    center = build_center()
    try:
        start = await center.start()
        if start.phase != "running":
            raise RuntimeError(start)
        seed = await center.gateway.invoke("memory.rag", CapabilityRequest("demo-seed", "rag.ingest",
            MemoryWriteArguments((MemoryMaterial("demo-material", DEMO_MATERIAL, SourceRef("demo-agenda")),))))
        if not isinstance(seed.subsystem_reply, Completed) or seed.delivery_state != "received":
            raise RuntimeError(seed)
        accepted = center.gateway.accept_text("perception.user_text", UserTextInput(
            "demo-input", DEMO_INPUT, InputSource("demo", "runtime-session")))
        if not isinstance(accepted.subsystem_reply, Accepted):
            raise RuntimeError(accepted)

        async def wait_for_judgment():
            while not any(affair.status == "resolved" for affair in center.workspace.affairs.values()):
                if center.fault:
                    raise RuntimeError(center.fault)
                await asyncio.sleep(.02)
        await asyncio.wait_for(wait_for_judgment(), 10)
        result = {
            "mode": "scripted reasoning; silent simulated speech; process-memory workspace",
            "input": DEMO_INPUT,
            "affair_judgments": tuple(center.workspace.affairs.values()),
            "actions": tuple(center.workspace.actions.values()),
            "operation_evidence": tuple(entry.content for entry in center.workspace.inbox.values()
                if getattr(entry.content, "kind", None) == "operation.finished"),
            "counts": {"sample_frames": center.kernel.frame_number, "runs": len(center.workspace.runs),
                       "reports": sum(entry.kind == "report" for entry in center.workspace.inbox.values()),
                       "automatic_flows": len(center.workspace.flows)},
            "trace": tuple(center.trace),
        }
    finally:
        stopped = await center.stop(StopOptions(3000, "cancel"))
        if stopped.phase != "stopped":
            raise RuntimeError(f"Shutdown incomplete: {stopped}")
    result["stop"] = stopped
    return result


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(to_data(asyncio.run(run_demo())), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
