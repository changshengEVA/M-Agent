"""Construct and register built-ins. Starting them remains an explicit host action."""

from .contracts.data import Rejected
from .registry import SubsystemRegistry
from .subsystems.execution.speech import SpeechSubsystem
from .subsystems.execution.time_query import TimeQuerySubsystem
from .subsystems.memory.simple_rag import SimpleRagSubsystem
from .subsystems.perception.user_text import UserTextSubsystem


def build_registry() -> SubsystemRegistry:
    registry = SubsystemRegistry()
    registrations = (
        registry.register_perception(UserTextSubsystem()),
        registry.register_execution(SpeechSubsystem()),
        registry.register_execution(TimeQuerySubsystem()),
        registry.register_memory(SimpleRagSubsystem()),
    )
    for result in registrations:
        if isinstance(result, Rejected):
            raise RuntimeError(f"Built-in registration failed: {result.error}")
    return registry


def build_center(*, reasoning_adapter=None, speech_adapter=None, clock=None,
                 config=None, workspace=None, with_subject=True):
    """Assemble the runnable v0 system; ``await center.start()`` starts it.

    Defaults are a deterministic demo policy and silent simulated speech.
    Supply an object implementing ReasoningAdapter or SpeechAdapter to replace
    those boundaries. Set ``with_subject=False`` for autonomous flow-only use.
    Storage is bounded process memory and intentionally has no restart recovery.
    """
    from uuid import uuid4
    from .adapters.speech import SimulatedSpeechAdapter
    from .contracts.interfaces import HostContext, SystemClock
    from .control.center import ControlCenter
    from .subject import SubjectRunner
    from .subject.demo import DemoReasoningAdapter

    registry = build_registry()
    clock = clock or SystemClock()
    speech_adapter = speech_adapter or SimulatedSpeechAdapter(device_id="simulated-" + uuid4().hex, clock=clock)
    contexts = {descriptor.subsystem_id: HostContext(clock=clock, adapters={"speech": speech_adapter})
                for descriptor in registry.list_descriptors()}
    runner = SubjectRunner(reasoning_adapter or DemoReasoningAdapter(), clock=clock) if with_subject else None
    return ControlCenter(registry, contexts, workspace=workspace, config=config,
                         runner=runner, clock=clock)
