"""Tests for two-tier memory (endogenous gating, Stage context, deep archive recall) and Action tools."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import math
from pathlib import Path
import zoneinfo

from m_agent.adapters import ClockTool, LabConfig, format_clock_reading
from m_agent.contracts import SignalKind
from m_agent.core import UnconsciousContainer, VirtualClock
from m_agent.lab import LabSession
from m_agent.subsystems import (
    ActionSubsystem,
    ConsciousnessSubsystem,
    EmbeddingMemoryStore,
    InMemoryArchiveStore,
    KeywordMemoryStore,
    MemorySubsystem,
    SensorySubsystem,
    SqliteMarkdownArchiveStore,
)
from m_agent.subsystems.consciousness.clause_parser import ClauseParser


class _ScriptedBackend:
    """Minimal deterministic ConsciousnessBackend returning scripted chunks per call."""

    def __init__(self, scripts: list[str]) -> None:
        self._scripts = list(scripts)
        self.requests = []

    async def stream(self, request):
        idx = len(self.requests)
        self.requests.append(request)
        if idx < len(self._scripts):
            yield self._scripts[idx]


class _FakeEmbedClient:
    """Deterministic local embedding client for testing EmbeddingMemoryStore merging."""

    def __init__(self, mapping: dict[str, list[float]]) -> None:
        self._mapping = mapping
        self.calls: int = 0

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls += len(texts)
        out: list[list[float]] = []
        for t in texts:
            out.append(list(self._mapping[t]))
        return out


def test_clause_parser_and_action_tool_routing() -> None:
    parser = ClauseParser()
    chunks = [
        '<volition tool="CHECK_EMAIL">unre',
        "ad</volition>",
        '<thought open="1">三苏祠门票多少钱来着？</thought>',
        "<volition>好的，我这就说。</volition>",
        '<volition tool="clock"></volition>',
        '<volition tool="clock" />',
        "<thought></thought>",
        "<volition>   </volition>",
        "<thought>自闭合标签后面没被吞掉。</thought>",
    ]
    clauses = []
    for ch in chunks:
        clauses.extend(parser.feed(ch))
    clauses.extend(parser.flush())

    assert len(clauses) == 6
    assert (clauses[0].kind, clauses[0].tool, clauses[0].text) == ("volition", "check_email", "unread")
    assert (clauses[1].kind, clauses[1].is_open, clauses[1].text) == ("thought", True, "三苏祠门票多少钱来着？")
    assert (clauses[2].kind, clauses[2].tool, clauses[2].text) == ("volition", None, "好的，我这就说。")
    assert (clauses[3].kind, clauses[3].tool, clauses[3].text) == ("volition", "clock", "")
    assert (clauses[4].kind, clauses[4].tool, clauses[4].text) == ("volition", "clock", "")
    assert (clauses[5].kind, clauses[5].tool, clauses[5].text) == ("thought", None, "自闭合标签后面没被吞掉。")

    clock = VirtualClock(0)
    sensory = SensorySubsystem()
    backend = _ScriptedBackend([
        '<volition tool="lookup">三苏祠</volition>',
        "<thought>（默念）收到结果。</thought>",
        '<volition tool="missing_tool">abc</volition>',
        "<thought>（默念）工具未注册。</thought>",
        '<volition tool="boom">x</volition>',
        "<thought>（默念）工具报错了。</thought>",
        "<volition>你好</volition>",
    ])
    consciousness = ConsciousnessSubsystem(backend)
    sink_events: list[tuple[str, dict]] = []

    def _sink(text: str, meta: dict) -> None:
        sink_events.append((text, meta))

    def _tool_result_sink(tool_name: str, result_text: str, meta: dict) -> None:
        sensory.ingest(
            f"（工具返回 · {tool_name}）{result_text}",
            channel="tool",
            extra_payload={"reply_to": meta.get("focus_id", "")},
        )

    action = ActionSubsystem(sink=_sink, tool_result_sink=_tool_result_sink)

    async def _lookup(query: str, _meta: dict) -> str:
        await clock.sleep(100)
        return f"查到外部信息：{query}在东坡区"

    def _boom(_text: str, _meta: dict) -> str:
        raise RuntimeError("boom!")

    action.register_tool("lookup", _lookup)
    action.register_tool("boom", _boom)
    container = UnconsciousContainer(clock, [sensory, consciousness, action])

    sensory.ingest("帮我查查三苏祠", channel="dialog")
    clock.run_for(500)

    # First volition was a tool call: must NOT enter speech outputs.
    assert any(tc[1] == "lookup" and tc[2] == "三苏祠" for tc in action.tool_calls)
    assert all("三苏祠" not in out[1] for out in action.outputs)
    assert any(ev[1].get("tool") == "lookup" for ev in sink_events)

    clock.advance_to(120_000)
    sensory.ingest("试试未注册工具", channel="dialog")
    clock.run_for(500)

    clock.advance_to(240_000)
    sensory.ingest("试试异常工具", channel="dialog")
    clock.run_for(500)

    clock.advance_to(360_000)
    sensory.ingest("正常打个招呼", channel="dialog")
    clock.run_for(500)

    efference = [
        r for r in container.trace.records
        if r.event_type == "SIGNAL_EMITTED" and r.data["kind"] == "efference_copy"
    ]
    assert any(r.data["payload"].get("tool") == "lookup" and "正在调用工具[lookup]" in r.data["payload"]["text"] for r in efference)

    tool_returns = [
        r for r in container.trace.records
        if r.event_type == "SIGNAL_EMITTED"
        and r.data["kind"] == "sensory_onset"
        and r.data["payload"].get("channel") == "tool"
    ]
    assert any("东坡区" in r.data["payload"]["text"] for r in tool_returns)
    assert any("未注册的工具：missing_tool" in r.data["payload"]["text"] for r in tool_returns)
    assert any("工具[boom]执行异常：RuntimeError: boom!" in r.data["payload"]["text"] for r in tool_returns)
    assert any(out[1] == "你好" for out in action.outputs)


def test_episode_buffer_gating_and_max_window_flush() -> None:
    # 1) Lawful silence on high-urgency dialog (closed passive thought, no volition/open/memory echo)
    # MUST NOT pollute long-term store or archive!
    clock_sil = VirtualClock(0)
    sensory_sil = SensorySubsystem()
    store_sil = KeywordMemoryStore()
    archive_sil = InMemoryArchiveStore()
    memory_sil = MemorySubsystem(store_sil, archive=archive_sil)
    cons_sil = ConsciousnessSubsystem(_ScriptedBackend(["<thought>（默念）随便打个招呼，不用回。</thought>"]))
    UnconsciousContainer(clock_sil, [sensory_sil, cons_sil, memory_sil])

    sensory_sil.ingest("嗯嗯哈哈", channel="dialog")  # u0=0.85, but agent stays silent!
    clock_sil.run_for(20_000)
    assert len(store_sil._entries) == 0
    assert len(archive_sil._entries) == 0

    # 2) Unengaged low-urgency env stimulus + closed passive thought -> evaporates without storing.
    clock1 = VirtualClock(0)
    sensory1 = SensorySubsystem()
    store1 = KeywordMemoryStore()
    archive1 = InMemoryArchiveStore()
    memory1 = MemorySubsystem(store1, archive=archive1)
    cons1 = ConsciousnessSubsystem(_ScriptedBackend(["<thought>（默念）窗外风声跟我没关系。</thought>"]))
    UnconsciousContainer(clock1, [sensory1, cons1, memory1])

    sensory1.ingest("窗外风吹动了树叶", channel="env")
    clock1.run_for(20_000)
    assert len(store1._entries) == 0
    assert len(archive1._entries) == 0
    assert clock1.pending_count() == 0

    # 3) Curious open thought (kappa > 0) with low-urgency stimulus -> consolidates after 15s.
    clock2 = VirtualClock(0)
    sensory2 = SensorySubsystem()
    store2 = KeywordMemoryStore()
    archive2 = InMemoryArchiveStore()
    memory2 = MemorySubsystem(store2, archive=archive2)
    cons2 = ConsciousnessSubsystem(_ScriptedBackend(['<thought open="1">（默念）咦，这个声音挺奇怪？</thought>']))
    UnconsciousContainer(clock2, [sensory2, cons2, memory2])

    sensory2.ingest("门外传来奇怪的敲击声", channel="env")
    clock2.advance_to(10_000)
    assert len(store2._entries) == 0  # Still debouncing before 15s gap.
    clock2.advance_to(35_000)
    assert len(store2._entries) == 1
    assert len(archive2._entries) == 1
    assert store2._entries[0][3].get("archive_id") == archive2._entries[0][0]

    # 4) Engaged dialog + volition -> consolidates; continuous dialog flushes at episode_max_ms=45s.
    clock3 = VirtualClock(0)
    sensory3 = SensorySubsystem()
    store3 = KeywordMemoryStore()
    archive3 = InMemoryArchiveStore()
    memory3 = MemorySubsystem(store3, archive=archive3, episode_gap_ms=15_000, episode_max_ms=45_000)
    cons3 = ConsciousnessSubsystem(
        _ScriptedBackend([
            "<volition>我听见了。</volition>",
            "<volition>还在听。</volition>",
            "<volition>继续说。</volition>",
            "<volition>明白了。</volition>",
            "<volition>好的。</volition>",
            "<volition>记下了。</volition>",
        ])
    )
    action3 = ActionSubsystem()
    UnconsciousContainer(clock3, [sensory3, cons3, action3, memory3])

    for k in range(6):
        clock3.advance_to(k * 10_000)
        sensory3.ingest(f"连续对话第{k + 1}句关于架构改造", channel="dialog")
    assert len(store3._entries) >= 1
    assert len(archive3._entries) >= 1
    clock3.advance_to(90_000)
    assert len(store3._entries) >= 1
    assert store3._entries[0][3].get("archive_id") is not None


def test_near_duplicate_merge_and_reload_dedupe(tmp_path: Path) -> None:
    async def _run_kw() -> None:
        kw = KeywordMemoryStore()
        id1 = await kw.add("年底工作要提前整理好项目成果和简历", {"created_ms": 1_000})
        id2 = await kw.add("（默念）年底工作要提前整理好项目成果和简历！", {"created_ms": 5_000})
        id3 = await kw.add("年底工作要提前整理好项目成果和简历呢", {"created_ms": 9_000})
        assert id1 == id2 == id3
        assert len(kw._entries) == 1
        meta = kw._entries[0][3]
        assert meta["reinforce_count"] == 3
        assert meta["last_active_ms"] == 9_000
        assert meta["stability_ms"] > 24 * 3_600_000

    asyncio.run(_run_kw())

    jsonl_path = tmp_path / "entries.jsonl"
    near_vec = [0.99, math.sqrt(1.0 - 0.99 * 0.99), 0.0]
    other_vec = [0.0, 0.0, 1.0]
    client = _FakeEmbedClient({
        "项目周报需要周五提交": [1.0, 0.0, 0.0],
        "周五前记得交项目周报": near_vec,
        "今天晚上下雨了": other_vec,
    })

    async def _run_emb() -> None:
        s1 = EmbeddingMemoryStore(client, path=jsonl_path)
        eid1 = await s1.add("项目周报需要周五提交", {"created_ms": 1_000})
        assert eid1 == "emb:1"

        s2 = EmbeddingMemoryStore(client, path=jsonl_path)
        assert "项目周报需要周五提交" in s2.known_texts()
        eid_dup = await s2.add("周五前记得交项目周报", {"created_ms": 20_000})
        assert eid_dup == "emb:1"
        assert len(s2._entries) == 1
        assert s2._entries[0][3]["reinforce_count"] == 2

        eid_new = await s2.add("今天晚上下雨了", {"created_ms": 30_000})
        assert eid_new == "emb:2"
        assert len(s2._entries) == 2

        s3 = EmbeddingMemoryStore(client, path=jsonl_path)
        assert len(s3._entries) == 2
        assert s3._entries[0][3]["reinforce_count"] == 2

        mem = MemorySubsystem(s3)
        assert "项目周报需要周五提交" in mem._encoded_texts
        assert "今天晚上下雨了" in mem._encoded_texts

    asyncio.run(_run_emb())


def test_physiological_decay_evicts_and_open_thought_triggers_endogenous_deep_recall() -> None:
    clock = VirtualClock(0)
    sensory = SensorySubsystem()
    store = KeywordMemoryStore()
    archive = InMemoryArchiveStore()
    memory = MemorySubsystem(store, archive=archive, episode_gap_ms=15_000)
    cons = ConsciousnessSubsystem(
        _ScriptedBackend([
            "<volition>好的，记下蓝莓芝士蛋糕的配方了。</volition>",
            "<thought>（默念）嗯。</thought>",
            '<thought open="1">蓝莓芝士蛋糕的配方是什么来着？</thought>',
            "<thought>（默念）想起来了。</thought>",
        ])
    )
    action = ActionSubsystem()
    container = UnconsciousContainer(clock, [sensory, cons, action, memory])

    sensory.ingest("蓝莓芝士蛋糕需要淡奶油和饼干底", channel="dialog")
    clock.advance_to(20_000)
    assert len(store._entries) == 1
    assert len(archive._entries) == 1

    # Fresh entry is still searchable after 2 minutes.
    clock.advance_to(140_000)
    hits_fresh = asyncio.run(store.search("蓝莓芝士蛋糕", k=3, now_ms=clock.now_ms()))
    assert len(hits_fresh) == 1

    # Advance 5 simulated days -> evicted from active broadcast pool.
    clock.advance_to(5 * 86_400_000)
    sensory.ingest("今天想做甜点了", channel="env")
    clock.run_for(5_000)
    assert len(store._entries) == 0

    # Open seeking thought automatically triggers endogenous ArchiveStore deep recall -> MEMORY_ECHO!
    sensory.ingest("帮我回想一下蓝莓芝士蛋糕", channel="dialog")
    clock.run_for(20_000)

    echoes = [
        r for r in container.trace.records
        if r.event_type == "SIGNAL_EMITTED" and r.data["kind"] == "memory_echo"
    ]
    assert any(
        r.data["payload"].get("deep_recall") is True and "饼干底" in r.data["payload"]["text"]
        for r in echoes
    )
    # Deep recall also reinforces the remembered entry back into active memory store.
    assert len(store._entries) >= 1


def test_focus_plus_stage_context_retrieval() -> None:
    clock = VirtualClock(0)
    sensory = SensorySubsystem()
    store = KeywordMemoryStore()
    memory = MemorySubsystem(store, min_latency_ms=100, threshold=0.18)
    container = UnconsciousContainer(clock, [sensory, memory])

    memory.add_memory("三苏祠门票四十元")
    clock.run_for(50)

    # First turn puts "三苏祠" into Stage.
    sensory.ingest("三苏祠", channel="dialog", tau_p_ms=20_000)
    clock.advance_to(2_000)
    # Clear refractory so the follow-up tests Stage context boost (focus alone scores ~0.09 < 0.18).
    memory._last_recalled_ms.clear()

    sensory.ingest("那门票多少钱？", channel="dialog")
    clock.run_for(2_000)

    echoes = [
        r for r in container.trace.records
        if r.event_type == "SIGNAL_EMITTED" and r.data["kind"] == "memory_echo"
    ]
    assert any("四十元" in r.data["payload"]["text"] for r in echoes)


def test_sqlite_markdown_archive_chinese_fts_and_memo(tmp_path: Path) -> None:
    db_path = tmp_path / "memory" / "archive.sqlite"
    md_dir = tmp_path / "memory" / "archive"
    archive = SqliteMarkdownArchiveStore(db_path, md_dir)

    async def _populate_and_search() -> None:
        aid1 = await archive.record_episode(
            "询问三苏祠路线",
            ["[sensory_onset] 三苏祠怎么走？", "[volition] 沿三苏路向东步行十分钟。"],
            created_ms=10_000,
        )
        aid2 = await archive.write_memo(
            "项目 Project-X 周五评审，需准备 PPT",
            created_ms=20_000,
        )
        assert aid1 == "arc:1"
        assert aid2 == "arc:2"

        hits_zh = await archive.search_archive("三苏祠? OR 路线-东坡", k=3)
        assert len(hits_zh) >= 1
        assert hits_zh[0].archive_id == aid1

        hits_en = await archive.search_archive("Project-X PPT?", k=3)
        assert len(hits_en) >= 1
        assert hits_en[0].archive_id == aid2

        hits_empty = await archive.search_archive("???", k=3)
        assert hits_empty == []

    asyncio.run(_populate_and_search())

    md_file = md_dir / "sim-day-001.md"
    assert md_file.is_file()
    md_text = md_file.read_text(encoding="utf-8")
    assert "三苏祠" in md_text
    assert "Project-X" in md_text
    archive.close()


def test_email_tool_inflight_efference_and_final_volition_speaks() -> None:
    class _EmailBackend:
        def __init__(self) -> None:
            self.n = 0

        async def stream(self, request):
            self.n += 1
            if self.n == 1:
                yield "<thought>对方想看新邮件，先调工具查一下。</thought>"
                await request.sleep(300)
                yield '<volition tool="check_email">unread</volition>'
            elif self.n == 2:
                yield "<thought>查到了两封邮件，直接告诉他。</thought>"
                await request.sleep(300)
                yield "<volition>你有两封未读邮件：HR的体检通知和张三的周报汇总。</volition>"

    clock = VirtualClock(0)
    sensory = SensorySubsystem()
    archive = InMemoryArchiveStore()
    memory = MemorySubsystem(KeywordMemoryStore(), archive=archive)
    cons = ConsciousnessSubsystem(_EmailBackend())
    action = ActionSubsystem(
        tool_result_sink=lambda tn, rt, m: sensory.ingest(
            f"（工具返回 · {tn}）{rt}",
            channel="tool",
            extra_payload={"reply_to": m.get("focus_id", "")},
        )
    )

    async def _check_email(_query: str, _meta: dict) -> str:
        await clock.sleep(1200)
        return "1. HR《入职体检通知》；2. 张三《周五周报汇总》"

    action.register_tool("check_email", _check_email)
    container = UnconsciousContainer(clock, [sensory, memory, cons, action])

    sensory.ingest("帮我看看有什么邮件", channel="dialog")
    clock.advance_to(500)
    live_copies = [
        env
        for env in action.observe_envelopes(clock.now_ms())
        if env.kind == SignalKind.EFFERENCE_COPY and env.payload.get("tool") == "check_email"
    ]
    assert len(live_copies) == 1
    assert live_copies[0].tau_p_ms == 30_000.0
    copy_id = live_copies[0].signal_id

    clock.run_for(40_000)

    removed_events = [
        r
        for r in container.trace.records
        if r.event_type == "SIGNAL_REMOVED" and r.data.get("signal_id") == copy_id
    ]
    assert len(removed_events) == 1
    assert removed_events[0].timestamp_ms <= 2_000

    assert len(action.outputs) == 1
    assert "HR的体检通知" in action.outputs[0][1]
    assert "张三的周报汇总" in action.outputs[0][1]
    assert len(archive._entries) == 1


def test_long_tool_output_extracts_discrete_impressions_and_is_searchable() -> None:
    clock = VirtualClock(0)
    sensory = SensorySubsystem()
    store = KeywordMemoryStore()
    archive = InMemoryArchiveStore()
    memory = MemorySubsystem(store, archive=archive, episode_gap_ms=10_000)
    cons = ConsciousnessSubsystem(
        _ScriptedBackend([
            "<thought>收到邮件列表，记下来。</thought><volition>看到了这几封邮件。</volition>",
        ])
    )
    action = ActionSubsystem()
    UnconsciousContainer(clock, [sensory, memory, cons, action])

    sensory.ingest(
        "（工具返回 · gmail_recent）近 30 天共 2 封邮件：\n"
        "- [id=m1] 发件人：HR <hr@example.com> | 主题：下周二入职体检通知 | 摘要：请空腹携带身份证。\n"
        "- [id=m2] 发件人：张三 <z@example.com> | 主题：项目 Alpha 周五评审 | 摘要：请提前审阅 PPT。",
        channel="tool",
    )
    clock.run_for(25_000)

    assert len(store._entries) >= 2
    assert len(archive._entries) == 1

    # Advance past recent_exclusion_ms and confirm individual impression is directly searchable.
    clock.advance_to(120_000)
    hits = asyncio.run(store.search("下周二入职体检通知", k=3, now_ms=clock.now_ms()))
    assert hits and "入职体检通知" in hits[0].text


def test_clock_tool_formatting_timezones_and_closed_loop(tmp_path: Path) -> None:
    base_dt = datetime(2026, 12, 26, 13, 50, 5, tzinfo=timezone(timedelta(hours=8)))

    for local_arg in ("", "now", "看看现在几点"):
        res = format_clock_reading(base_dt, local_arg)
        assert "2026-12-26 13:50:05" in res
        assert "星期六" in res
        assert "UTC+08:00" in res

    utc_res = format_clock_reading(base_dt, "UTC")
    assert "2026-12-26 05:50:05" in utc_res
    assert "UTC+00:00 [UTC]" in utc_res

    p9_res = format_clock_reading(base_dt, "UTC+9")
    assert "2026-12-26 14:50:05" in p9_res
    assert "UTC+09:00" in p9_res

    m5_res = format_clock_reading(base_dt, "-05:00")
    assert "2026-12-26 00:50:05" in m5_res
    assert "UTC-05:00" in m5_res

    if "Asia/Tokyo" in zoneinfo.available_timezones():
        tokyo_res = format_clock_reading(base_dt, "Asia/Tokyo")
        assert "2026-12-26 14:50:05" in tokyo_res
        assert "UTC+09:00 [Asia/Tokyo]" in tokyo_res

    bad_tz = format_clock_reading(base_dt, "Mars/Phobos")
    assert "2026-12-26 13:50:05" in bad_tz
    assert "未识别时区" in bad_tz

    # Path-traversal strings must never be passed to ZoneInfo.
    traversal_res = format_clock_reading(base_dt, "../etc/passwd")
    assert "2026-12-26 13:50:05" in traversal_res
    assert "未识别时区" not in traversal_res

    bad_off = format_clock_reading(base_dt, "UTC+99")
    assert "2026-12-26 13:50:05" in bad_off
    assert "未识别时区偏移" in bad_off

    # Closed-loop VirtualClock integration with self-closing <volition tool="clock" />.
    clock = VirtualClock(0)
    sensory = SensorySubsystem()
    archive = InMemoryArchiveStore()
    memory = MemorySubsystem(KeywordMemoryStore(), archive=archive)
    backend = _ScriptedBackend([
        '<thought>看看时间。</thought><volition tool="clock" />',
        "<thought>知道了。</thought><volition>现在是2026年12月26日星期六13:50:05。</volition>",
    ])
    cons = ConsciousnessSubsystem(backend)
    action = ActionSubsystem(
        tool_result_sink=lambda tn, rt, m: sensory.ingest(
            f"（工具返回 · {tn}）{rt}",
            channel="tool",
            extra_payload={"reply_to": m.get("focus_id", "")},
        )
    )
    clock_tool = ClockTool(now_fn=lambda: base_dt, sleep=clock.sleep)
    action.register_tool("clock", clock_tool.read)
    container = UnconsciousContainer(clock, [sensory, memory, cons, action])

    sensory.ingest("现在几点了？", channel="dialog")
    clock.advance_to(40)
    live_copies = [
        env
        for env in action.observe_envelopes(clock.now_ms())
        if env.kind == SignalKind.EFFERENCE_COPY and env.payload.get("tool") == "clock"
    ]
    assert len(live_copies) == 1
    assert live_copies[0].payload["text"] == "（动作副本）正在调用工具[clock]"
    copy_id = live_copies[0].signal_id

    clock.advance_to(5_000)
    removed_events = [
        r
        for r in container.trace.records
        if r.event_type == "SIGNAL_REMOVED" and r.data.get("signal_id") == copy_id
    ]
    assert len(removed_events) == 1
    assert removed_events[0].timestamp_ms == 80

    tool_returns = [
        r
        for r in container.trace.records
        if r.event_type == "SIGNAL_EMITTED"
        and r.data["kind"] == "sensory_onset"
        and r.data["payload"].get("channel") == "tool"
    ]
    assert any(
        "2026-12-26 13:50:05" in r.data["payload"]["text"] and "星期六" in r.data["payload"]["text"]
        for r in tool_returns
    )

    assert len(backend.requests) >= 2
    gen2_user_msg = backend.requests[1].messages[1]["content"]
    assert "[已调用工具 clock]" in gen2_user_msg
    assert len(action.outputs) == 1
    assert "13:50:05" in action.outputs[0][1]

    # Verify LabSession registers "clock" out of the box and executes cleanly.
    async def _check_session() -> None:
        session = await LabSession.create(
            LabConfig(),
            backend="template",
            memory="keyword",
            data_dir=tmp_path,
            env_random=False,
        )
        try:
            assert "clock" in session.action._tools
            reading = await session.action._tools["clock"]("UTC", {})
            assert isinstance(reading, str) and "当前时间：" in reading and "UTC+00:00 [UTC]" in reading
        finally:
            session.close()

    asyncio.run(_check_session())


def test_preloaded_future_timestamp_recall_and_duplicate_text_refractory(tmp_path: Path) -> None:
    # 1) Preloaded EmbeddingMemoryStore entry whose created_ms is ahead of new session clock
    #    must still be eligible (not suppressed by recent_exclusion_ms).
    jsonl_path = tmp_path / "entries.jsonl"
    client = _FakeEmbedClient({
        "手机震动了一下": [1.0, 0.0, 0.0],
        "刚才听到震动": [0.95, math.sqrt(1.0 - 0.95 * 0.95), 0.0],
    })

    async def _seed_disk() -> None:
        s = EmbeddingMemoryStore(client, path=jsonl_path)
        await s.add("手机震动了一下", {"created_ms": 99_000_000})

    asyncio.run(_seed_disk())
    reloaded = EmbeddingMemoryStore(client, path=jsonl_path)
    assert reloaded._entries[0][3].get("_preloaded") is True

    clock1 = VirtualClock(78_000_000)
    sensory1 = SensorySubsystem()
    mem1 = MemorySubsystem(reloaded, min_latency_ms=100, recent_exclusion_ms=60_000)
    c1 = UnconsciousContainer(clock1, [sensory1, mem1])
    sensory1.ingest("刚才听到震动", channel="dialog")
    clock1.run_for(500)
    echoes1 = [
        r for r in c1.trace.records
        if r.event_type == "SIGNAL_EMITTED" and r.data["kind"] == "memory_echo"
    ]
    assert len(echoes1) == 1
    assert "手机震动了一下" in echoes1[0].data["payload"]["text"]

    # Internal _preloaded flag must NOT be persisted back to disk on rewrite.
    reloaded.touch(reloaded._entries[0][0], 78_000_500)
    disk_text = jsonl_path.read_text(encoding="utf-8")
    assert "_preloaded" not in disk_text

    # 2) Two entries with identical text but different entry IDs must only echo once in refractory window.
    clock2 = VirtualClock(0)
    sensory2 = SensorySubsystem()
    store2 = KeywordMemoryStore(merge_threshold=1.1)  # Force two separate IDs with same text.
    mem2 = MemorySubsystem(store2, min_latency_ms=100, refractory_ms=30 * 60_000, threshold=0.25)
    c2 = UnconsciousContainer(clock2, [sensory2, mem2])

    mem2.add_memory("手机震动了一下")
    mem2.add_memory("手机震动了一下")
    clock2.run_for(50)
    assert len(store2._entries) == 2

    sensory2.ingest("手机震动了一下", channel="dialog")
    clock2.run_for(5_000)
    echoes2 = [
        r for r in c2.trace.records
        if r.event_type == "SIGNAL_EMITTED" and r.data["kind"] == "memory_echo"
    ]
    assert len(echoes2) == 1
