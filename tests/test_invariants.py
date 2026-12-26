"""Deterministic mechanism invariant tests on VirtualClock (architecture §6.3)."""
from __future__ import annotations

from m_agent.contracts import SignalKind
from m_agent.core import P_MIN, UnconsciousContainer, ValveParams, VirtualClock, kappa_at, presence, urgency
from m_agent.subsystems import (
    ActionSubsystem,
    BaseSubsystem,
    ConsciousnessSubsystem,
    DriveSubsystem,
    IntentionSubsystem,
    KeywordMemoryStore,
    MemorySubsystem,
    SensorySubsystem,
    TemplateBackend,
)


class _Probe(BaseSubsystem):
    def __init__(self, name: str = "probe") -> None:
        super().__init__(name)


def _ignitions(container: UnconsciousContainer, focus_id: str | None = None):
    out = []
    for rec in container.trace.records:
        if rec.event_type != "IGNITION_BROADCAST":
            continue
        if focus_id is None or rec.data["focus_id"] == focus_id:
            out.append(rec)
    return out


# 1. Single discharge assertion
def test_invariant_1_single_discharge_and_monotonic_presence() -> None:
    clock = VirtualClock(0)
    sensory = SensorySubsystem()
    probe = _Probe()
    container = UnconsciousContainer(clock, [sensory, probe])

    s_env = sensory.ingest("一次性外部脉冲", channel="dialog", u0=0.85, p0=0.9, tau_p_ms=5_000)
    seen_p: list[float] = []
    orig_on_b = probe.on_broadcast

    def _capture(pkt, ctx):
        for item in pkt.stage:
            if item.signal_id == s_env.signal_id:
                seen_p.append(item.presence_p)
        orig_on_b(pkt, ctx)

    probe.on_broadcast = _capture  # type: ignore[method-assign]

    for k in range(1, 15):
        clock.advance_to(k * 2_000)
        probe.emit(SignalKind.CUSTOM, {"text": f"p{k}"}, p0=0.9, u0=0.95, tau_p_ms=3_000)

    clock.run_for(30_000)
    assert len(_ignitions(container, s_env.signal_id)) == 1
    assert len(seen_p) >= 2
    assert all(seen_p[i] > seen_p[i + 1] for i in range(len(seen_p) - 1))


# 2. Busy-gap suppression (short interruption rebounds, long interaction evaporates)
def test_invariant_2_busy_gap_short_and_long() -> None:
    # Short interruption: rebounds after sensory cools down.
    clock1 = VirtualClock(0)
    sensory1 = SensorySubsystem()
    probe1 = _Probe()
    c1 = UnconsciousContainer(clock1, [sensory1, probe1])

    open_env = probe1.emit(
        SignalKind.CUSTOM,
        {"text": "未闭合想法"},
        p0=0.9,
        u0=0.45,
        tau_p_ms=30_000,
        tau_r_ms=3_000,
        kappa=0.6,
    )
    clock1.advance_to(1_000)
    sensory1.ingest("打断一", channel="dialog")
    clock1.advance_to(3_500)
    sensory1.ingest("打断二", channel="dialog")
    clock1.advance_to(30_000)

    times = [rec.timestamp_ms for rec in _ignitions(c1, open_env.signal_id)]
    assert times[0] == 0
    assert not any(1_000 <= t <= 5_500 for t in times)
    assert any(5_500 < t <= 30_000 for t in times)

    # Long interaction: 5 min of pulses every 2.5s causes open_env to evaporate without rebound.
    clock2 = VirtualClock(0)
    sensory2 = SensorySubsystem()
    probe2 = _Probe()
    c2 = UnconsciousContainer(clock2, [sensory2, probe2])

    open_env2 = probe2.emit(
        SignalKind.CUSTOM,
        {"text": "会被长对话淹没的想法"},
        p0=0.9,
        u0=0.45,
        tau_p_ms=30_000,
        tau_r_ms=3_000,
        kappa=0.6,
    )
    clock2.advance_to(1_000)
    sensory2.ingest("连续对话 0", channel="dialog")
    for k in range(1, 121):
        clock2.advance_to(1_000 + k * 2_500)
        sensory2.ingest(f"连续对话 {k}", channel="dialog")
    clock2.run_for(30_000)

    times2 = [rec.timestamp_ms for rec in _ignitions(c2, open_env2.signal_id)]
    assert times2 == [0]


# 3. Closure zero-replay assertion
def test_invariant_3_closure_zero_replay() -> None:
    clock = VirtualClock(0)
    probe = _Probe()
    container = UnconsciousContainer(clock, [probe])

    open_env = probe.emit(
        SignalKind.CUSTOM,
        {"text": "待闭合"},
        p0=0.9,
        u0=0.45,
        tau_p_ms=30_000,
        tau_r_ms=3_000,
        kappa=0.6,
    )
    assert len(_ignitions(container, open_env.signal_id)) == 1

    # Close at 1_000ms (after first broadcast, before natural rebound).
    clock.advance_to(1_000)
    assert presence(open_env, 1_000) > 0.6
    open_env.kappa = 0.0
    container.ctx.notify_signal_changed()

    for t in (5_000, 10_000, 15_000, 20_000, 30_000, 60_000, 120_000):
        clock.advance_to(t)
        assert urgency(open_env, t) == 0.0

    assert len(_ignitions(container, open_env.signal_id)) == 1


# 4. Night wakeup, anti-deadlock rest, and IDLE_SLEEP when closed
def test_invariant_4_night_wakeup_and_idle_sleep() -> None:
    clock = VirtualClock(0)
    drive = DriveSubsystem()
    store = KeywordMemoryStore()
    memory = MemorySubsystem(store)
    container = UnconsciousContainer(clock, [drive, memory])

    memory.add_memory("年底工作计划还没有确定最终方向")
    memory.add_memory("年底工作要提前整理好项目成果和简历")
    d_env = drive.add("年底工作还没着落", last_fired_offset_ms=2 * 3_600_000)

    # Off-stage drive has P == 0 before waking.
    assert presence(d_env, 0) == 0.0

    # Advance 4 hours; drive should wake naturally around +2.36h.
    clock.run_for(4 * 3_600_000)
    drive_hits = _ignitions(container, d_env.signal_id)
    assert len(drive_hits) == 1
    wake_t = drive_hits[0].timestamp_ms
    assert int(2.2 * 3_600_000) <= wake_t <= int(2.6 * 3_600_000)

    # After firing, on-stage P(t) decays back to 0 within ~2 minutes while kappa stays alive off-stage.
    assert presence(d_env, wake_t + 180_000) <= P_MIN
    assert kappa_at(d_env, wake_t + 180_000) > ValveParams().u_floor

    # Echo chain settles quickly; no further ignition in next 1h, and next wake >= 1h away.
    all_after = [r for r in _ignitions(container) if r.timestamp_ms > wake_t + 60_000]
    assert not any(r.timestamp_ms <= wake_t + 3_600_000 for r in all_after)
    assert clock.pending_count() <= 1
    if container.next_wake_ms is not None:
        assert container.next_wake_ms - clock.now_ms() >= 3_600_000 - 1_000

    # Variant: closing the drive yields IDLE_SLEEP and zero pending timers.
    clock2 = VirtualClock(0)
    drive2 = DriveSubsystem()
    c2 = UnconsciousContainer(clock2, [drive2])
    d2 = drive2.add("已了结的长期关切", last_fired_offset_ms=2 * 3_600_000)
    drive2.close(d2.signal_id)
    clock2.run_for(1_000)
    assert any(r.event_type == "IDLE_SLEEP" for r in c2.trace.records)
    assert clock2.pending_count() == 0


# 5. Intention daytime recovery, cue-triggered ignition, and natural expiry
def test_invariant_5_intention_recovery_cue_and_expiry() -> None:
    # Daytime recovery after 4 min of dialog pulses.
    clock = VirtualClock(0)
    sensory = SensorySubsystem()
    intention = IntentionSubsystem()
    c = UnconsciousContainer(clock, [sensory, intention])

    intent = intention.add("帮对方对比两份周报差异")
    assert len(_ignitions(c, intent.signal_id)) == 1

    last_pulse = 0
    for k in range(1, 97):  # 4 minutes at 2.5s intervals
        last_pulse = k * 2_500
        clock.advance_to(last_pulse)
        sensory.ingest(f"聊点别的 {k}", channel="dialog")

    during = [r for r in _ignitions(c, intent.signal_id) if 0 < r.timestamp_ms <= last_pulse]
    assert during == []

    clock.advance_to(last_pulse + 60_000)
    recovered = [r for r in _ignitions(c, intent.signal_id) if r.timestamp_ms > last_pulse]
    assert len(recovered) >= 1
    # Verify recovery happened in daytime (Theta still clearly above U_floor).
    assert recovered[0].data["theta"] > ValveParams().u_floor + 0.1

    # Cue-triggered ignition.
    clock_cue = VirtualClock(0)
    sensory_cue = SensorySubsystem()
    intention_cue = IntentionSubsystem()
    c_cue = UnconsciousContainer(clock_cue, [sensory_cue, intention_cue])
    cue_env = intention_cue.add("把结论发给小张", cue="小张")
    assert _ignitions(c_cue, cue_env.signal_id) == []

    clock_cue.advance_to(5_000)
    sensory_cue.ingest("刚看到小张上线了", channel="dialog")
    cue_hits = _ignitions(c_cue, cue_env.signal_id)
    assert len(cue_hits) == 1
    assert cue_hits[0].timestamp_ms - 5_000 <= 5

    # Natural expiry under constant high busy Theta for 10h.
    clock_exp = VirtualClock(0)
    intention_exp = IntentionSubsystem()
    busy = _Probe("busy")
    c_exp = UnconsciousContainer(clock_exp, [intention_exp, busy])
    for i in range(3):
        busy.emit(
            SignalKind.EFFERENCE_COPY,
            {"text": f"b{i}"},
            p0=1.0,
            u0=0.0,
            tau_p_ms=1e12,
            stage_onset_ms=0,
            notify=False,
        )
    busy_env = intention_exp.add("会被压制过期的临时意图")
    c_exp.evaluate()
    assert _ignitions(c_exp, busy_env.signal_id) == []

    clock_exp.run_for(10 * 3_600_000)
    assert _ignitions(c_exp, busy_env.signal_id) == []
    assert all(e.signal_id != busy_env.signal_id for e in intention_exp.observe_envelopes(clock_exp.now_ms()))


# 6. Pruner visibility window alignment + no focus duplication + no internal IDs
def test_invariant_6_pruner_drops_evaporated_thoughts() -> None:
    class _DistinctBackend:
        def __init__(self) -> None:
            self.requests = []
            self._texts = ["早期旧念头ALPHA", "中期念头GAMMA", "最新念头DELTA"]

        async def stream(self, request):
            idx = len(self.requests)
            self.requests.append(request)
            txt = self._texts[idx] if idx < len(self._texts) else "收尾"
            yield f"<thought>（默念）{txt}</thought>"

    clock = VirtualClock(0)
    sensory = SensorySubsystem()
    recorder = _DistinctBackend()
    consciousness = ConsciousnessSubsystem(recorder)
    UnconsciousContainer(clock, [sensory, consciousness])

    sensory.ingest("第一句话", channel="dialog")
    clock.run_for(2_000)
    assert len(recorder.requests) == 1

    # Advance 200s so thought A (tau_p=30s) has P <= P_MIN.
    clock.advance_to(200_000)
    sensory.ingest("第二句话（最近）", channel="env")
    clock.run_for(100)
    assert len(recorder.requests) == 2

    # Inject a fresh recent clause right before a third broadcast.
    recent_env = consciousness.emit(
        SignalKind.THOUGHT,
        {"text": "新鲜念头BETA"},
        p0=0.8,
        u0=0.05,
        tau_p_ms=30_000,
        notify=False,
    )
    assert recent_env.onset_ms == clock.now_ms()
    sensory.ingest("第三句话", channel="dialog")
    clock.run_for(100)
    assert len(recorder.requests) == 3

    req = recorder.requests[-1]
    user_msg = req.messages[1]["content"]
    assert "早期旧念头ALPHA" not in user_msg
    assert "新鲜念头BETA" in user_msg
    # Focus must NOT be duplicated in "舞台其它在场信号" and internal signal_ids must NOT leak.
    assert user_msg.count("第三句话") == 1
    assert "sensory:" not in user_msg
    assert "consciousness:" not in user_msg


# 7. Off-stage latent signals (drive, unmatched cue intention, suppressed env) NEVER leak into Stage/LLM/Theta
def test_offstage_latent_signals_never_leak_into_stage_prompt_or_theta() -> None:
    class _CaptureBackend:
        def __init__(self) -> None:
            self.requests = []

        async def stream(self, request):
            self.requests.append(request)
            yield "<thought>（默念）嗯。</thought>"

    clock = VirtualClock(0)
    sensory = SensorySubsystem()
    drive = DriveSubsystem()
    intention = IntentionSubsystem()
    backend = _CaptureBackend()
    cons = ConsciousnessSubsystem(backend)
    container = UnconsciousContainer(clock, [sensory, drive, intention, cons])

    # Latent off-stage drive and unmatched cue intention.
    drive.add("年底工作还没着落", last_fired_offset_ms=2 * 3_600_000)
    intention.add("把结论发给小张", cue="小张")

    # Unrelated dialog: theta must start at bare U_floor = 0.12 (zero self-suppression, zero latent inflation).
    sensory.ingest("昨天晚上熬夜了，今天有点困", channel="dialog")
    clock.run_for(200)

    b1 = _ignitions(container)[0]
    assert b1.data["theta"] == ValveParams().u_floor
    assert b1.data["stage_ids"] == ["sensory:1"]
    prompt = "\n".join(m["content"] for m in backend.requests[0].messages)
    assert "年底工作还没着落" not in prompt
    assert "把结论发给小张" not in prompt
    assert "drive:" not in prompt
    assert "intention:" not in prompt

    # Suppressed weak env noise while stage is busy must NOT enter next broadcast's stage.
    clock.advance_to(1_000)
    busy_probe = sensory.ingest("连续对话一", channel="dialog")
    # Artificially raise Theta above env default (0.62) via on-stage efference copies.
    for i in range(4):
        cons.emit(
            SignalKind.EFFERENCE_COPY,
            {"text": f"busy{i}"},
            p0=0.9,
            u0=0.02,
            tau_p_ms=20_000,
            stage_onset_ms=clock.now_ms(),
            notify=False,
        )
    weak = sensory.ingest("窗外微弱树叶声", channel="env", u0=0.50)
    assert len(_ignitions(container, weak.signal_id)) == 0
    sensory.ingest("高优打断事件", channel="dialog", u0=0.95)
    clock.run_for(100)
    last_b = _ignitions(container)[-1]
    assert weak.signal_id not in last_b.data["stage_ids"]
    assert busy_probe.signal_id in last_b.data["stage_ids"]


# 8. Autonomous progress refresh & closure without closes/advances IDs
def test_autonomous_intention_and_drive_resolution() -> None:
    clock = VirtualClock(0)
    sensory = SensorySubsystem()
    thought_probe = _Probe("consciousness")
    intention = IntentionSubsystem()
    drive = DriveSubsystem()
    UnconsciousContainer(clock, [sensory, thought_probe, intention, drive])

    d_env = drive.add("年底工作还没着落", last_fired_offset_ms=2 * 3_600_000)
    i_env = intention.add("帮对方对比两份周报差异")
    clock.run_for(500)
    assert i_env.kappa > 0.0 and d_env.kappa > 0.0

    # Related thought refreshes intention without closing it.
    clock.advance_to(20_000)
    thought_probe.emit(SignalKind.THOUGHT, {"text": "正在看这两份周报差异"}, p0=0.8, u0=0.85, tau_p_ms=20_000)
    clock.run_for(100)
    assert i_env.kappa > 0.0
    assert i_env.onset_ms == 20_000

    # Anxiety mention must NOT close drive.
    clock.advance_to(30_000)
    sensory.ingest("年底工作还没着落，好焦虑啊", channel="dialog")
    clock.run_for(100)
    assert d_env.kappa > 0.0

    # Resolution evidence closes both autonomously without any signal_id!
    clock.advance_to(40_000)
    sensory.ingest("太好了，年底工作已经着落了，拿到offer了", channel="dialog")
    clock.run_for(100)
    assert d_env.kappa == 0.0

    clock.advance_to(50_000)
    sensory.ingest("两份周报差异已经对比完了", channel="dialog")
    clock.run_for(100)
    assert i_env.kappa == 0.0


# Consciousness mechanics: interrupt splicing, deferred baton closure, own rebound
def test_consciousness_interrupt_baton_and_rebound() -> None:
    clock = VirtualClock(0)
    sensory = SensorySubsystem()
    backend = TemplateBackend(pace_ms=600)
    consciousness = ConsciousnessSubsystem(backend)
    action = ActionSubsystem()
    container = UnconsciousContainer(clock, [sensory, consciousness, action])

    # Mid-stream interrupt at +200ms while waiting 600ms between thought and volition.
    sensory.ingest("能帮我看看吗？", channel="dialog")
    clock.advance_to(200)
    assert consciousness.is_streaming
    sensory.ingest("等等，先看这个！", channel="dialog")
    clock.run_for(5_000)

    interrupts = [r for r in container.trace.records if r.event_type == "STREAM_INTERRUPTED"]
    assert len(interrupts) >= 1
    assert "注意到" in interrupts[0].data["prefix"]

    # Deferred baton closure: interrupting before the first chunk of a rebound must NOT lose kappa!
    class _SlowReboundBackend:
        def __init__(self) -> None:
            self.requests = []

        async def stream(self, request):
            idx = len(self.requests)
            self.requests.append(request)
            if idx == 0:
                yield '<thought open="1">（默念）这是个悬而未决的问题？</thought>'
            elif idx == 1:
                # Rebound generation stalls before emitting first chunk.
                await request.sleep(2_000)
                yield "<thought>（默念）不会被吐出</thought>"
            else:
                yield "<thought>（默念）先回应打断。</thought>"

    clock_b = VirtualClock(0)
    sensory_b = SensorySubsystem()
    rec_b = _SlowReboundBackend()
    cons_b = ConsciousnessSubsystem(rec_b)
    UnconsciousContainer(clock_b, [sensory_b, cons_b])

    sensory_b.ingest("触发问题", channel="env")
    clock_b.advance_to(5_000)
    # Rebound started (idx==1) and stalled waiting 2000ms. Verify open env STILL has kappa > 0!
    open_env = cons_b.get("consciousness:1")
    assert open_env is not None and open_env.kappa > 0.0
    sensory_b.ingest("外部临时插话", channel="dialog")
    clock_b.run_for(100)
    # Because idx==1 was interrupted before emitting any clause, open_env kappa MUST remain intact!
    assert open_env.kappa > 0.0

    # Normal rebound without pre-first-chunk interrupt closes baton exactly once.
    class _OpenOnceBackend:
        def __init__(self) -> None:
            self.requests = []

        async def stream(self, request):
            self.requests.append(request)
            if len(self.requests) == 1:
                yield '<thought open="1">（默念）这是个悬而未决的问题？</thought>'
            else:
                yield "<thought>（默念）接上刚才，想明白了。</thought>"

    clock2 = VirtualClock(0)
    sensory2 = SensorySubsystem()
    rec2 = _OpenOnceBackend()
    cons2 = ConsciousnessSubsystem(rec2)
    UnconsciousContainer(clock2, [sensory2, cons2])

    sensory2.ingest("触发问题", channel="env")
    clock2.advance_to(20_000)
    # Initial generation + exactly 1 rebound generation (closed thoughts must not self-loop).
    assert len(rec2.requests) == 2
    first_env = cons2.get("consciousness:1")
    assert first_env is not None and first_env.kappa == 0.0
    open_envs = [e for e in cons2.observe_envelopes(clock2.now_ms()) if e.kappa > 0.0]
    assert open_envs == []


def test_persona_injection_preserves_protocol_and_zero_theta_inflation() -> None:
    from m_agent.subsystems.consciousness import SYSTEM_PROMPT, build_system_prompt

    assert build_system_prompt(None) == SYSTEM_PROMPT
    assert build_system_prompt("   ") == SYSTEM_PROMPT

    class _CaptureBackend:
        def __init__(self) -> None:
            self.requests = []

        async def stream(self, request):
            self.requests.append(request)
            yield "<thought>（默念）嗯。</thought>"

    clock = VirtualClock(0)
    sensory = SensorySubsystem()
    backend = _CaptureBackend()
    cons = ConsciousnessSubsystem(backend, persona="说话简短温和，像熟人夜聊。")
    container = UnconsciousContainer(clock, [sensory, cons])

    sensory.ingest("夜深了", channel="dialog")
    clock.run_for(100)

    b1 = _ignitions(container)[0]
    assert b1.data["theta"] == ValveParams().u_floor
    sys_msg = backend.requests[0].messages[0]["content"]
    assert SYSTEM_PROMPT in sys_msg
    assert "说话简短温和，像熟人夜聊。" in sys_msg

    # Hot-update persona without restarting runtime.
    cons.set_persona("冷静干练，直击重点。")
    clock.advance_to(30_000)
    sensory.ingest("汇报进度", channel="dialog")
    clock.run_for(100)
    sys_msg2 = backend.requests[1].messages[0]["content"]
    assert "冷静干练，直击重点。" in sys_msg2
    assert "熟人夜聊" not in sys_msg2
