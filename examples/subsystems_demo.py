"""Explicit calls to four registered modules, without a controller or subject."""

import asyncio
import json
import sys

from m_agent.adapters.speech import SimulatedSpeechAdapter
from m_agent.bootstrap import build_registry
from m_agent.contracts.data import (CapabilityRequest, Completed, InputSource,
    MemoryMaterial, MemoryWriteArguments, Ready, RetrievalArguments, SourceRef,
    SpeechArguments, StopOptions, Stopped, TimeArguments, UserTextInput)
from m_agent.contracts.interfaces import HostContext
from m_agent.contracts.validation import to_data


async def main():
    registry = build_registry()
    modules = [registry.get(item.subsystem_id) for item in registry.list_descriptors()]
    try:
        for module in modules:
            adapters = {"speech": SimulatedSpeechAdapter()} if module.descriptor.subsystem_id == "execution.speech" else {}
            result = await module.start(HostContext(adapters=adapters))
            if not isinstance(result, Ready):
                raise RuntimeError(result)
        text = registry.get("perception.user_text")
        clock = registry.get("execution.time")
        memory = registry.get("memory.rag")
        speech = registry.get("execution.speech")

        receipt = text.accept(UserTextInput("input-1", "请根据已有资料说明安排", InputSource("demo", "session-1")))
        current = await clock.call(CapabilityRequest("time-1", "clock.now", TimeArguments("UTC")))
        written = await memory.ingest(CapabilityRequest("write-1", "rag.ingest", MemoryWriteArguments((
            MemoryMaterial("note-1", "本阶段先完成子系统协议与注册，下一阶段再接控制中枢。", SourceRef("demo-notes")),))))
        retrieved = await memory.retrieve(CapabilityRequest("query-1", "rag.retrieve", RetrievalArguments("子系统注册")))
        for reply in (current, written, retrieved):
            if not isinstance(reply, Completed) or reply.report.payload.outcome != "succeeded":
                raise RuntimeError(reply)
        operation = speech.submit(CapabilityRequest("speech-1", "speech.speak", SpeechArguments("先完成子系统协议与注册。")))

        async def wait_for_speech():
            while True:
                snapshot = speech.get_request(operation.receipt.request_ref).value
                if snapshot.result_report is not None:
                    return snapshot.result_report
                await asyncio.sleep(0.005)
        final_report = await asyncio.wait_for(wait_for_speech(), 2)

        print(json.dumps(to_data({"input": receipt, "time": current.report.payload.value,
                                  "retrieval": retrieved.report.payload.value,
                                  "speech_simulation": final_report.payload}), ensure_ascii=False, indent=2))
        # This demo is the temporary receiver. Production acknowledgement belongs
        # to the future controller, after a workspace has taken ownership.
        for module in modules:
            batch = module.sample(64)
            module.ack_reports(tuple(report.ref for report in batch.reports))
    finally:
        for module in reversed(modules):
            result = await module.stop(StopOptions(1000, "cancel"))
            if not isinstance(result, Stopped):
                raise RuntimeError(result)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    asyncio.run(main())
