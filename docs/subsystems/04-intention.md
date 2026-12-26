# 04 · 临时意图子系统（`IntentionSubsystem`）

## 1. 定位与职责

`IntentionSubsystem` 填补“30 秒短时闪念”与“数月长期关切”之间的**分钟～小时级在途事项**空白（例如刚答应帮对方对比两份文档、或等待某个线索触发再处理）。它**只保存未竟挂念的张力与线索条件，绝不维护步骤状态机或任务 DAG**；被打断后可在日间交互间隙凭中程张力自然浮现。对应架构文档 [§4.5](../architecture/01-system-architecture.md#45-临时意图--近期任务子系统intentionsubsystem)。

## 2. 产出的信号

默认值定义见 [intention.py](file:///e:/AI/M-Agent/src/m_agent/subsystems/intention.py#L22-L54)：

| `kind` | 模式 | `p0` | 默认 `u0` | 台上 `τP` | 台下 `τκ` | 默认 `τR` | 默认 `κ` | `payload` 字段 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `episodic_intention` | 普通在途意图 | `0.85` | `0.50` | `30 s` | `2 h` (`7,200,000 ms`) | `60 s` (`60,000 ms`) | `0.45` | `text`, `cue`, `cue_keywords` |
| `episodic_intention` | 带线索潜伏意图（`cue` 非空） | `0.85` | `0.10` | `30 s` | `2 h` | `60 s` | `0.10` | `text`, `cue`, `cue_keywords` |

> **未上台不入 `Stage`**：临时意图创建时 `stage_onset_ms = None`，在台下潜伏期间 `P(t) == 0.0`——既不抬高实时门槛 `Θ(t)`，也不泄露进意识流 Prompt；仅当赢得广播或命中线索重武装夺冠后才上台留痕 `30 s`。

## 3. 输入通道

- **外部 API**：
  - `add(text, *, kappa=None, u0=None, p0=0.9, tau_p_ms=2h, tau_r_ms=60s, cue=None)`；线索关键词按空白、`、`、`,`、`，` 切分。
  - `close(signal_id)`：置 `κ ← 0.0` 并通知容器。
  - `refresh(signal_id)`：将 `onset_ms` 与 `last_fired_ms` 刷新为当前时刻，`fired_count = max(1, fired_count)` 并通知容器（在途推进保鲜，避免正在顺畅干活时反复催促）。
- **广播反应（`on_broadcast`）**（[intention.py](file:///e:/AI/M-Agent/src/m_agent/subsystems/intention.py)）：
  - 若焦点为 `SENSORY_ONSET` 且某条未闭合（`κ > 0`）意图的 `cue_keywords` **全部为焦点文本的子串** → **重武装点火**：`last_fired_ms=None, onset_ms=now, u0=0.80, κ=max(κ, 0.45)` 并通知容器；
  - 对非自身相关广播运行两级本地自治门控（[resolution.py](file:///e:/AI/M-Agent/src/m_agent/subsystems/resolution.py)）：
    - 先经 `RelevanceScorer`（离线 `KeywordRelevanceScorer` / 在线 `EmbeddingRelevanceScorer`）初筛相关性；
    - 对高相关 `SENSORY_ONSET` / `VOLITION`（排除未完成工具调用）再经 `ClosureJudge`（离线 `RuleClosureJudge` / 在线 `LLMClosureJudge`）异步确认达成/取消后自主置 `κ ← 0.0`；
    - 对高相关 `THOUGHT` / `VOLITION` / `EFFERENCE_COPY` 未闭合项自动刷新 `onset_ms` 与 `last_fired_ms`（在途推进保鲜）。

## 4. 运转流程

![临时意图子系统状态流转与线索点火流程](../assets/subsystems/04-intention-flow.png)

## 5. 一个典型时间线

> **说明**：示例仅用于说明机制，不是系统必须达成的目标（INV-4，反补 Bug 式拟合）。

挂载感官 + 临时意图，`0 ms` 添加一条普通临时意图 `"对比两份周报"`，随后每 `2.5 s` 注入一条 `dialog` 脉冲持续 `50 s`（共 20 条，最后一条在 `50,000 ms`），按内核实跑：
- **`0 ms`**：意图首次广播（`U=0.500, Θ=0.120`）；
- **`2.5 s ~ 50 s`**：连续对话把 `Θ` 维持在高位，意图完全被压制，零次插嘴；
- **`57,953 ms`**（最后一句对话后约 `7.95 s`）：`Θ` 随短时感官退潮回落，意图在日间间隙以 **`U=0.249, Θ=0.249`** 自然恢复广播（明显高于静夜底噪 `U_floor=0.12`）；
- 若后续无人理会且未闭合，将在 `79,318 ms`、`100,759 ms` 等时刻继续受 `τR=60s` 约束回弹；若持续被压制超过数小时（`P ≤ 0.02`），则零僵尸单自然过期。

## 6. 与其他子系统的交互

- **接收**：来自感官的线索触发（`SENSORY_ONSET`），以及经两级本地自治门控监听的广播推进/达成证据（零 `closes` / `advances` ID 依赖）；
- **引发**：恢复广播后，`ConsciousnessSubsystem` 会产生“又想起：……”默念，`MemorySubsystem` 也会借此检索相关记忆。

## 7. 可观测性

- **Trace 事件**：`SIGNAL_EMITTED`（`episodic_intention`）、`ENVELOPE_UPDATED`（刷新/线索重武装/放电）、`KAPPA_CLOSED`、`IGNITION_BROADCAST`、`SIGNAL_REMOVED`。
- **实验台表现**：舞台下方蓝色节点 `临时意图`（`#60A5FA` / `#2563EB`）；时间轴「输入」泳道出现蓝色菱形；标签页「挂念·暗流」展示进度条 `U / Θ` 与手动「推进」「闭合」按钮。

## 8. v1 已知局限与待实验问题

- **只能由实验者/轨道注入**：v1 中 LLM 无法自己创建新的临时意图；
- **`cue` 只做子串全匹配**：[intention.py](file:///e:/AI/M-Agent/src/m_agent/subsystems/intention.py#L99-L112) 使用 `all(kw in focus_text for kw in keywords)`，没有语义/向量匹配；
- **离线规则判定仅为降级方案**：真实语境下复杂语义推进/达成判定依赖在线注入的 `EmbeddingRelevanceScorer` 与 `LLMClosureJudge`。

## 9. 代码索引

- 源码：[intention.py](file:///e:/AI/M-Agent/src/m_agent/subsystems/intention.py)
- 测试：[test_invariants.py](file:///e:/AI/M-Agent/tests/test_invariants.py)（不变量 5）· [test_tracks.py](file:///e:/AI/M-Agent/tests/test_tracks.py)

