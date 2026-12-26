"""Stateless stage sampler and real-time threshold competition valve."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from m_agent.contracts.signals import SignalEnvelope, StageItemSnapshot
from m_agent.core.dynamics import ValveParams, kappa_at, presence, theta, urgency, vitality


def _freeze_payload(payload: Any) -> Mapping[str, Any]:
    if isinstance(payload, Mapping):
        return MappingProxyType(dict(payload))
    if payload is None:
        return MappingProxyType({})
    return MappingProxyType({"text": str(payload), "value": payload})


def _snapshot_of(env: SignalEnvelope, presence_p: float, t_ms: int) -> StageItemSnapshot:
    return StageItemSnapshot(
        signal_id=env.signal_id,
        source=env.source,
        kind=env.kind,
        onset_ms=env.onset_ms,
        presence_p=presence_p,
        is_unclosed=kappa_at(env, t_ms) > 0.0,
        payload=_freeze_payload(env.payload),
    )


class StageSampler:
    """Samples on-stage envelopes (P > p_min) into an immutable tuple ordered by P desc."""

    @staticmethod
    def sample(
        envs_with_owner: Sequence[tuple[str, SignalEnvelope]],
        t_ms: int,
        params: ValveParams = ValveParams(),
    ) -> tuple[StageItemSnapshot, ...]:
        items: list[tuple[float, str, StageItemSnapshot]] = []
        for _, env in envs_with_owner:
            p = presence(env, t_ms)
            if p > params.p_min:
                items.append((p, env.signal_id, _snapshot_of(env, p, t_ms)))
        items.sort(key=lambda row: (-row[0], row[1]))
        return tuple(row[2] for row in items)


@dataclass(frozen=True)
class ValveDecision:
    """Result of a single stateless competition valve evaluation."""

    fired: bool
    threshold_theta: float
    stage_p_sum: float
    winner_env: SignalEnvelope | None
    winner_u: float
    winner_p: float
    candidates_digest: list[dict[str, Any]]


class CompetitionValve:
    """Stateless winner-take-all threshold competition valve."""

    @staticmethod
    def select(
        envs_with_owner: Sequence[tuple[str, SignalEnvelope]],
        t_ms: int,
        params: ValveParams = ValveParams(),
    ) -> ValveDecision:
        envs = [env for _, env in envs_with_owner]
        th, stage_p_sum = theta(envs, t_ms, params)

        best_key: tuple[float, float, int, str] | None = None
        best_env: SignalEnvelope | None = None
        best_u = 0.0
        best_p = 0.0
        digest: list[dict[str, Any]] = []

        for env in envs:
            if vitality(env, t_ms) <= params.p_min:
                continue
            p = presence(env, t_ms)
            u = urgency(env, t_ms)
            kap = kappa_at(env, t_ms)
            digest.append(
                {
                    "signal_id": env.signal_id,
                    "source": env.source,
                    "presence_p": round(p, 6),
                    "urgency_u": round(u, 6),
                    "kappa": round(kap, 6),
                }
            )
            # Tie-break: higher U, higher P, earlier onset, lexicographical signal_id.
            key = (u, p, -env.onset_ms, env.signal_id)
            if best_key is None or (
                key[0] > best_key[0]
                or (
                    key[0] == best_key[0]
                    and (
                        key[1] > best_key[1]
                        or (
                            key[1] == best_key[1]
                            and (
                                key[2] > best_key[2]
                                or (key[2] == best_key[2] and key[3] < best_key[3])
                            )
                        )
                    )
                )
            ):
                best_key = key
                best_env = env
                best_u = u
                best_p = p

        fired = best_env is not None and best_u > th
        return ValveDecision(
            fired=fired,
            threshold_theta=th,
            stage_p_sum=stage_p_sum,
            winner_env=best_env if fired else None,
            winner_u=best_u,
            winner_p=best_p,
            candidates_digest=digest,
        )
