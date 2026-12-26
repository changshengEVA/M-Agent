"""Dump a deterministic VirtualClock trace + P/U/Theta ground-truth fixture for JS mirror parity."""
from __future__ import annotations

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from m_agent.core import (  # noqa: E402
    P_MIN,
    UnconsciousContainer,
    ValveParams,
    VirtualClock,
    kappa_at,
    presence,
    theta,
    urgency,
    vitality,
)
from m_agent.lab.tracks import load_builtin_track, schedule_track  # noqa: E402
from m_agent.subsystems import (  # noqa: E402
    ActionSubsystem,
    ConsciousnessSubsystem,
    DriveSubsystem,
    IntentionSubsystem,
    KeywordMemoryStore,
    MemorySubsystem,
    SensorySubsystem,
    TemplateBackend,
)

START_MS = 21 * 3_600_000 + 40 * 60_000


def main() -> int:
    clock = VirtualClock(start_ms=START_MS)
    sensory = SensorySubsystem()
    memory = MemorySubsystem(KeywordMemoryStore())
    consciousness = ConsciousnessSubsystem(TemplateBackend(pace_ms=600))
    intention = IntentionSubsystem()
    drive = DriveSubsystem()
    action = ActionSubsystem()
    container = UnconsciousContainer(
        clock,
        [sensory, memory, consciousness, intention, drive, action],
        params=ValveParams(),
    )

    drive.add("年底工作还没着落", last_fired_offset_ms=2 * 3_600_000)
    memory.add_memory("三苏祠在眉山市东坡区，离三苏路不远")
    track = load_builtin_track("demo_ask_way")

    def _dispatch(ev: dict) -> None:
        t = ev.get("type")
        txt = ev.get("text", "")
        if t == "dialog":
            sensory.ingest(txt, channel="dialog")
        elif t == "intention":
            intention.add(txt)

    schedule_track(track, clock, _dispatch)

    # Also test a mid-run parameter change to verify versioned PARAMS_CHANGED parity.
    clock.schedule_at(START_MS + 45_000, lambda: container.set_params(ValveParams(u_floor=0.18, beta=0.15)))

    sample_count = 300
    duration_ms = 120_000
    samples: list[dict] = []

    for i in range(sample_count):
        target = START_MS + int((i * duration_ms) / (sample_count - 1))
        clock.advance_to(target)
        now = clock.now_ms()
        live_envs = []
        for sub in container.subsystems:
            live_envs.extend(sub.observe_envelopes(now))
        th, _ = theta(live_envs, now, container.params)
        env_values = {}
        for env in live_envs:
            if vitality(env, now) > P_MIN:
                env_values[env.signal_id] = {
                    "p": presence(env, now),
                    "u": urgency(env, now),
                    "kappa": kappa_at(env, now),
                }
        samples.append({"t": now, "theta": th, "envs": env_values})

    out_path = ROOT / "tests" / "fixtures" / "mirror_fixture.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "start_ms": START_MS,
        "records": [r.to_dict() for r in container.trace.records],
        "samples": samples,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    print(f"Wrote {out_path} ({len(payload['records'])} records, {len(samples)} samples)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
