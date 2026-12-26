"""Zero-dependency core data contracts and subsystem protocols for M-Agent v1."""
from m_agent.contracts.clock import CancelHandle, RuntimeContext
from m_agent.contracts.signals import (
    BroadcastPacket,
    SignalEnvelope,
    SignalKind,
    StageItemSnapshot,
)
from m_agent.contracts.subsystem import (
    IdentityCalibrator,
    PreValveCalibrator,
    StreamingConsciousness,
    Subsystem,
)

__all__ = [
    "BroadcastPacket",
    "CancelHandle",
    "IdentityCalibrator",
    "PreValveCalibrator",
    "RuntimeContext",
    "SignalEnvelope",
    "SignalKind",
    "StageItemSnapshot",
    "StreamingConsciousness",
    "Subsystem",
]
