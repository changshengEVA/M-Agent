"""Pure three-function (P, kappa, U) dynamics and earliest-crossing solver."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import math

from m_agent.contracts.signals import SignalEnvelope

P_MIN: float = 0.02


@dataclass(frozen=True)
class ValveParams:
    """Stateless real-time threshold competition valve parameters."""

    u_floor: float = 0.12
    beta: float = 0.20
    theta_max: float = 0.78
    p_min: float = P_MIN


def eff_tau_kappa(env: SignalEnvelope) -> float:
    """Effective decay constant for off-stage tension kappa(t) and pre-discharge u(t)."""
    return env.tau_p_ms if env.tau_kappa_ms is None else env.tau_kappa_ms


def presence(env: SignalEnvelope, t_ms: int) -> float:
    """On-stage working-memory trace P_i(t), active only after stage_onset_ms."""
    if env.stage_onset_ms is None:
        return 0.0
    dt = t_ms - env.stage_onset_ms
    if dt <= 0:
        return env.p0
    if env.tau_p_ms <= 0:
        return 0.0
    return env.p0 * math.exp(-dt / env.tau_p_ms)


def kappa_at(env: SignalEnvelope, t_ms: int) -> float:
    """Off-stage unclosed tension ceiling kappa_i(t) decaying over tau_kappa_ms."""
    if env.kappa <= 0.0:
        return 0.0
    dt = t_ms - env.onset_ms
    if dt <= 0:
        return env.kappa
    tk = eff_tau_kappa(env)
    if tk <= 0:
        return 0.0
    return env.kappa * math.exp(-dt / tk)


def urgency(env: SignalEnvelope, t_ms: int) -> float:
    """Competition urgency U_i(t) before and after broadcast discharge / recharge anchor."""
    if env.last_fired_ms is None:
        dt_onset = t_ms - env.onset_ms
        if dt_onset <= 0:
            return env.u0
        tk = eff_tau_kappa(env)
        if tk <= 0:
            return 0.0
        return env.u0 * math.exp(-dt_onset / tk)

    kap = kappa_at(env, t_ms)
    if kap <= 0.0:
        return 0.0
    dt_fire = t_ms - env.last_fired_ms
    if dt_fire <= 0:
        return 0.0
    if env.tau_r_ms <= 0:
        return kap
    return kap * (1.0 - math.exp(-dt_fire / env.tau_r_ms))


def vitality(env: SignalEnvelope, t_ms: int) -> float:
    """Overall envelope liveness combining on-stage presence, unclosed kappa, and armed u."""
    armed_u = urgency(env, t_ms) if env.last_fired_ms is None else 0.0
    return max(presence(env, t_ms), kappa_at(env, t_ms), armed_u)


def theta(
    envs: Sequence[SignalEnvelope],
    t_ms: int,
    params: ValveParams = ValveParams(),
) -> tuple[float, float]:
    """Compute instantaneous threshold Theta(t) and active on-stage presence sum."""
    stage_p_sum = 0.0
    for env in envs:
        p = presence(env, t_ms)
        if p > params.p_min:
            stage_p_sum += p
    value = min(params.theta_max, params.u_floor + params.beta * stage_p_sum)
    return value, stage_p_sum


def _is_candidate(env: SignalEnvelope, t_now: int, params: ValveParams) -> bool:
    if vitality(env, t_now) <= params.p_min:
        return False
    if env.last_fired_ms is None:
        return urgency(env, t_now) > params.u_floor
    return kappa_at(env, t_now) > params.u_floor


def _candidate_bound_end_ms(env: SignalEnvelope, t_now: int, params: ValveParams, max_t: int) -> int:
    tk = eff_tau_kappa(env)
    if params.u_floor <= 0.0 or tk <= 0.0:
        return max_t
    bound0 = env.u0 if env.last_fired_ms is None else env.kappa
    if bound0 <= params.u_floor:
        return t_now
    t_reach = env.onset_ms + tk * math.log(bound0 / params.u_floor)
    if t_reach >= max_t:
        return max_t
    return max(t_now, int(math.ceil(t_reach)))


def _candidate_bound_at(env: SignalEnvelope, t_ms: int) -> float:
    return urgency(env, t_ms) if env.last_fired_ms is None else kappa_at(env, t_ms)


def find_next_crossing(
    envs: Sequence[SignalEnvelope],
    t_now: int,
    params: ValveParams = ValveParams(),
    max_horizon_ms: int = 7 * 86_400_000,
) -> int | None:
    """Find the earliest integer t > t_now where max_cand U(t) > Theta(t).

    Uses an adaptive step scan scaled to the shortest still-active timescale,
    followed by integer bisection to pinpoint the smallest crossing ms with g(t) > 0.
    """
    candidates = [env for env in envs if _is_candidate(env, t_now, params)]
    if not candidates:
        return None

    max_t = t_now + max(1, int(max_horizon_ms))
    t_end = min(
        max_t,
        max(_candidate_bound_end_ms(env, t_now, params, max_t) for env in candidates),
    )
    if t_end <= t_now:
        return None

    stage_envs = [env for env in envs if presence(env, t_now) > params.p_min]

    def gap(t_ms: int) -> float:
        th, _ = theta(stage_envs, t_ms, params)
        best_u = 0.0
        for cand in candidates:
            u = urgency(cand, t_ms)
            if u > best_u:
                best_u = u
        return best_u - th

    # Fast check at immediate next millisecond.
    if gap(t_now + 1) > 0.0:
        return t_now + 1

    prev_t = t_now + 1
    t = prev_t
    while t < t_end:
        # Compute shortest relevant timescale still actively evolving at t.
        scales: list[float] = []
        for s_env in stage_envs:
            if s_env.tau_p_ms > 0.0 and presence(s_env, t) > params.p_min:
                scales.append(s_env.tau_p_ms)
        for cand in candidates:
            if _candidate_bound_at(cand, t) <= params.u_floor or vitality(cand, t) <= params.p_min:
                continue
            tk = eff_tau_kappa(cand)
            if tk > 0.0:
                scales.append(tk)
            if (
                cand.last_fired_ms is not None
                and cand.tau_r_ms > 0.0
                and (t - cand.last_fired_ms) <= 10.0 * cand.tau_r_ms
            ):
                scales.append(cand.tau_r_ms)

        if not scales:
            break
        step = max(1, int(0.05 * min(scales)))
        next_t = min(t_end, t + step)
        if gap(next_t) > 0.0:
            # Integer bisection on (prev_t, next_t] to find smallest integer with g > 0.
            lo = prev_t
            hi = next_t
            while lo + 1 < hi:
                mid = (lo + hi) // 2
                if gap(mid) > 0.0:
                    hi = mid
                else:
                    lo = mid
            return hi
        prev_t = next_t
        t = next_t

    return None
