# 02 · 记忆子系统（`MemorySubsystem`）

## 1. 定位与职责

`MemorySubsystem` 承担自治编码与非阻塞异步联想检索：收到广播后不阻塞容器，而是在独立协程里检索历史记忆，命中后延迟至少 `min_latency_ms` 再以 `MEMORY_ECHO` 投回舞台；同时对每条记忆维护条目级不应期，防止同一条记忆在静夜或回声链中无限复读。对应架构文档 [§4.3](../architecture/01-system-architecture.md#43-异步记忆子系统memorysubsystem)。

## 2. 产出的信号

参数定义见 [memory.py](file:///e:/AI/M-Agent/src/m_agent/subsystems/memory.py#L204-L315)：

| `kind` | `p0` | `u0` | `τP` | `τR` | `κ` | 计入短时现场 | `payload` 字段 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `memory_echo` | `0.70` | `0.30 + 0.55 × clamp((score - thr) / (1 - thr), 0, 1)` | `20000 ms` | `1000 ms` | `0.0` | `True` | `text`（带 `（记忆回声）` 前缀）, `raw_text`, `entry_id`, `score`, `reply_to`, 可选 `archive_id` |

默认运行参数：`refractory_ms = 30 min`、`recent_exclusion_ms = 60 s`、`min_latency_ms = 800 ms`、`episode_gap_ms = 15 s`、`episode_max_ms = 45 s`、`min_encode_urgency = 0.75`；相似度阈值 `threshold` 取底层 store 的 `default_threshold`（`KeywordMemoryStore = 0.25`，`EmbeddingMemoryStore = 0.55`）。

## 3. 输入通道

- **外部 API**：`add_memory(text, meta=None)` 注入种子记忆，自动标记 `seeded=True`（不受 `recent_exclusion_ms` 过滤且不受衰减淘汰影响，可立即被联想检索到）；在实验台通过 `add_memory` 注入时同时写入 `ArchiveStore` 备忘。
- **广播反应（`on_broadcast`）**：
  - **两档分工（自动弱检索 vs 内生深回想）**：广播总线侧运行异步联想弱检索；当意识流发出未闭合求索念头（`focus.kind == THOUGHT and focus.is_unclosed`）且活跃池未命中合格记忆时，自动下潜检索档案库 `ArchiveStore`（[archive.py](file:///e:/AI/M-Agent/src/m_agent/subsystems/archive.py)），命中结果以原生 `MEMORY_ECHO` 投回舞台并同步强化回活跃记忆池。已废弃早期的 `tool="recall"` / `tool="memo"` 记忆伪工具调用。
  - **情景缓冲与内生参与度门控编码**：`SENSORY_ONSET` / `THOUGHT` / `VOLITION` / `MEMORY_ECHO`（仅跳过外发工具调用指令本身，工具经 `SensorySubsystem` 返回的感知结果与其他外部刺激平权参与舞台、联想与记忆巩固）先进入内存短时情景缓冲；通过 `ctx.schedule_at` 单次消抖定时器在**静默满 `episode_gap_ms`（15 s）**或**连续累积满 `episode_max_ms`（45 s）**时封口。仅当该幕包含主体内生参与证据时才异步巩固入库（高 `u0` 的普通 `dialog` 若选择合法沉默则不污染档案库）：
    1. 出现 `VOLITION`（开口或行动）；
    2. 出现未闭合张力（`is_unclosed == True`）；
    3. 激起了 `MEMORY_ECHO` 记忆共振。
  - **跨会话去重、近邻合并与遗忘淘汰**：
    - `MemorySubsystem` 启动时从 `store.known_texts()` 预载已落盘文本集合；
    - 写入时对近重复条目（`KeywordMemoryStore` 归一化精确匹配或 Jaccard `>= 0.85`；`EmbeddingMemoryStore` 余弦 `>= 0.88`）执行合并强化（刷新 `last_active_ms` 并把 `stability_ms` 乘 `1.35`，上限 30 天）而不新增重复行；
    - 非种子条目按艾宾浩斯保持率 `R(t) = exp(-(now - last_active_ms) / stability_ms)` 衰减（默认初始 `stability_ms = 24 h`，每次召回或合并强化）；检索时惰性将 `R(t) < 0.05` 的陈旧条目移出广播活跃池，但其在 `ArchiveStore` 中的完整记录仍可通过未闭合求索念头 `<thought open="1">` 触发内生深回想查回。
  - **异步检索（`Focus + Stage` 组合语境 + 深回想）**：当焦点为 `SENSORY_ONSET` / `THOUGHT` / `VOLITION` / `MEMORY_ECHO` / `EPISODIC_INTENTION` / `LONG_TERM_DRIVE`（仅跳过带 `tool` 标记的外发工具调用指令）时，通过 `ctx.spawn` 启动检索（同时以 `focus` 主权重和最多 2 条台上非自身余音拼接的语境查询 `0.88×` 系数检索活跃池；若焦点是未闭合求索念头且活跃池未命中，则自动回退检索 `ArchiveStore` 并将命中结果以原生 `MEMORY_ECHO` 投回舞台），取 `k=5` 候选后按以下条件过滤并取 top-1：
    1. `score >= threshold`；
    2. `source_signal_id != focus_id` 且 `focus_id` 不在 `source_signal_ids` 中；
    3. 非种子条目需满足 `now - created_ms >= recent_exclusion_ms`；
    4. `now - last_recalled_ms[entry_id] >= refractory_ms`（条目级不应期）。
  - 检索耗时不足 `min_latency_ms` 时通过 `await ctx.sleep(...)` 补足最小联想延迟；睡醒后再校验一次不应期，强化该条目 `touch(entry_id, emit_now)` 并记录 `_last_recalled_ms[entry_id]` 后发出 `MEMORY_ECHO`。

## 4. 运转流程

![记忆子系统自治编码与异步联想检索流程](../assets/subsystems/02-memory-flow.png)

## 5. 一个典型时间线

> **说明**：示例仅用于说明机制，不是系统必须达成的目标（INV-4，反补 Bug 式拟合）。

假设命中记忆 `score = 0.60`，在 `t = 0 ms` 发出查询：
- `KeywordMemoryStore`（`thr = 0.25`）：`u0 = 0.30 + 0.55 × (0.35 / 0.75) = 0.5567`；
- `EmbeddingMemoryStore`（`thr = 0.55`）：`u0 = 0.30 + 0.55 × (0.05 / 0.45) = 0.3611`；
- 在 `t = 800 ms`（`min_latency_ms` 满足时）投出 `MEMORY_ECHO`；
- 该回声包络的 `p0 = 0.70, τP = 20000 ms`，一直驻留舞台直至 **`71,107 ms`**（`P = 0.02`）自然蒸发；
- 同一条 `entry_id` 在随后 **30 分钟**内进入不应期，不会再次高分弹出。

## 6. 与其他子系统的交互

- **接收**：所有除 `EFFERENCE_COPY` / `CUSTOM` 外的焦点广播都能触发它的联想；
- **引发**：吐出的 `MEMORY_ECHO` 若越过 `Θ(t)` 夺冠广播，`ConsciousnessSubsystem` 会产生“想起来了……”默念，同时 `MemorySubsystem` 自身又会以该记忆的 `raw_text` 继续做下一跳联想，直至相关记忆全部进入不应期而自然平息。

## 7. 可观测性

- **Trace 事件**：`SIGNAL_EMITTED`（`memory_echo`）、`IGNITION_BROADCAST`、`ENVELOPE_UPDATED`、`SIGNAL_REMOVED`；在实验台手动写入记忆种子会额外记一条 `NOTE`。
- **实验台表现**：舞台右上绿色节点 `记忆`（`#34D399` / `#059669`）；时间轴「产出」泳道显示绿色实心圆点；心智长卷记为绿色竖线条目 `记忆回声`。

## 8. v1 已知局限与待实验问题

- **关键词记忆只是降级方案**：`KeywordMemoryStore` 使用去前缀后的字符二元组 Jaccard 相似度，缺乏语义泛化；真实语义联想需配置 `.env` 的 Embedding 启用 `EmbeddingMemoryStore`。
- **Embedding 存储目前为纯内存 + JSONL 原子重写**：[memory.py](file:///e:/AI/M-Agent/src/m_agent/subsystems/memory.py) 逐条做线性余弦扫描，适合小规模实验，未引入向量索引。
- **巩固摘要仍为纯规则拼接**：v1.5 已接入物理门控情景缓冲、近邻合并、保持率衰减淘汰与工具侧 SQLite FTS5 / Markdown 档案库（`ArchiveStore`），尚未接入 LLM 生成式摘要巩固或语义邻域连坐冷却。
- **单次只吐 top-1**：每次广播最多返回 1 条最高分记忆。
- **`EmbeddingMemoryStore` 无法在 `VirtualClock` 下运行**：它调用真实 HTTP 协程，仅用于 `RealTimeAsyncClock` 实验台。

## 9. 代码索引

- 源码：[memory.py](file:///e:/AI/M-Agent/src/m_agent/subsystems/memory.py) · 档案库：[archive.py](file:///e:/AI/M-Agent/src/m_agent/subsystems/archive.py) · 向量客户端：[embedding.py](file:///e:/AI/M-Agent/src/m_agent/adapters/embedding.py)
- 测试：[test_invariants.py](file:///e:/AI/M-Agent/tests/test_invariants.py)（不变量 4）· [test_memory_and_tools.py](file:///e:/AI/M-Agent/tests/test_memory_and_tools.py) · [test_adapters.py](file:///e:/AI/M-Agent/tests/test_adapters.py)

