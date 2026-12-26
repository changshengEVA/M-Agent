"""Unconscious infrastructure container kernel for M-Agent v1."""
from m_agent.core.clock_impl import RealTimeAsyncClock, VirtualClock
from m_agent.core.container import UnconsciousContainer
from m_agent.core.dynamics import (
    P_MIN,
    ValveParams,
    eff_tau_kappa,
    find_next_crossing,
    kappa_at,
    presence,
    theta,
    urgency,
    vitality,
)
from m_agent.core.trace import TraceLog, TraceRecord
from m_agent.core.valve import CompetitionValve, StageSampler, ValveDecision

__all__ = [
    "CompetitionValve",
    "P_MIN",
    "RealTimeAsyncClock",
    "StageSampler",
    "TraceLog",
    "TraceRecord",
    "UnconsciousContainer",
    "ValveDecision",
    "ValveParams",
    "VirtualClock",
    "eff_tau_kappa",
    "find_next_crossing",
    "kappa_at",
    "presence",
    "theta",
    "urgency",
    "vitality",
]
