"""In-stage streaming consciousness subsystem package."""
from m_agent.subsystems.consciousness.backends import (
    ConsciousnessBackend,
    RecordingBackend,
    TemplateBackend,
)
from m_agent.subsystems.consciousness.clause_parser import Clause, ClauseParser
from m_agent.subsystems.consciousness.context_pruner import (
    SYSTEM_PROMPT,
    ContextPruner,
    GenerationRequest,
    build_system_prompt,
)
from m_agent.subsystems.consciousness.stream_engine import ConsciousnessSubsystem

__all__ = [
    "Clause",
    "ClauseParser",
    "ConsciousnessBackend",
    "ConsciousnessSubsystem",
    "ContextPruner",
    "GenerationRequest",
    "RecordingBackend",
    "SYSTEM_PROMPT",
    "TemplateBackend",
    "build_system_prompt",
]
