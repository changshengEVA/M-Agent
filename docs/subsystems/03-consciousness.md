# 03 · 意识流子系统（`ConsciousnessSubsystem`）

## 1. 定位与职责

`ConsciousnessSubsystem` 是嵌在舞台内部的流式自回归意识模块（而非顶层调度器）。它在 `IDLE` / `STREAMING` 双态间切换：收到广播时启动（或中断续写）后端流式生成，按 `<thought>` / `<volition>` 标签切片吐回舞台，并用**接力棒闭合**与**基于 `P(t)` 的视野裁剪**维持与舞台一致的记忆边界。对应架构文档 [§4.7](../architecture/01-system-architecture.md#47-舞台内意识流模块consciousnesssubsystem)。

## 2. 产出的信号

参数定义见 [stream_engine.py](file:///e:/AI/M-Agent/src/m_agent/subsystems/consciousness/stream_engine.py#L127-L153)：

| `kind` | `p0` | `u0` | `τP` | `τR` | `κ` | `payload` 字段 |
| --- | --- | --- | --- | --- | --- | --- |
| `thought` | `0.80` | `0.45` | `30000 ms` | `3000 ms` | `open="1"` 时 `0.50`，否则 `0.0` | `text`, `open`, `reply_to`, `gen_id` |
| `volition` | `0.80` | `0.82` | `20000 ms` | `3000 ms` | `0.0` | `text`, `open`, `reply_to`, `gen_id`, 可选 `tool` |

## 3. 输入通道

- **没有外部注入 API**：它只响应全局广播。
- **响应规则 `_should_respond`**（[stream_engine.py](file:///e:/AI/M-Agent/src/m_agent/subsystems/consciousness/stream_engine.py#L43-L50)）：
  - 焦点来自其他子系统 → 响应；
  - 焦点来自自身 → 仅当该包络满足 `kappa > 0 and fired_count >= 2`（**未闭合疑问回弹**）时才响应，并将其作为新流局部的 `baton_env` 延迟交棒（仅当新流**实际产出第一条子句**时才置前驱 `κ ← 0`，避免首包前被打断丢失挂念）；自身已闭合的 `thought / volition` 一律忽略，防止自激空转。
- **打断续写 `on_interrupt_broadcast`**（仅当 `is_streaming == True` 时由容器路由）：取消旧生成协程、异步 `aclose()` 旧生成器、记录 `STREAM_INTERRUPTED`（含保留的原始文本前缀），再以 `interrupted_prefix` 重新调用后端续写；回答外部打断不会误清此前独立等待回弹的旧 `open` 念头。
- **视野裁剪 `ContextPruner`**（[context_pruner.py](file:///e:/AI/M-Agent/src/m_agent/subsystems/consciousness/context_pruner.py)）：组装送入后端的 prompt 时，**只保留自身短时痕迹 `> P_MIN` 的近期念头**；`Stage` 列表排除自身及当前 `Focus`（消除焦点复读），且**不向 LLM 暴露内部 `signal_id`**。
- **标签解析 `ClauseParser`**（[clause_parser.py](file:///e:/AI/M-Agent/src/m_agent/subsystems/consciousness/clause_parser.py)）：解析 `<thought>` 与 `<volition>` 及属性 `open="1|true|yes"`、`tool="..."`（仅用于真正的外部动作工具；已彻底移除 `closes` / `advances` 与记忆伪工具）；标签外的纯文本在句末标点（`。！？!?\n`）或 `flush()` 时退化为 `thought`。
- **延迟单话头接力棒**：同一生成链路或回弹时，仅在产出下一句新子句进入 `_handle_clause` 的瞬间，将局部 `baton_env.kappa` 置为 `0.0`。

## 4. 运转流程

![意识流子系统流式状态机与中断续写流程](../assets/subsystems/03-consciousness-flow.png)

## 5. 一个典型时间线

> **说明**：示例仅用于说明机制，不是系统必须达成的目标（INV-4，反补 Bug 式拟合）。

使用 `TemplateBackend(pace_ms=600)` 挂载感官 + 意识流 + 动作三个子系统，在 `0 ms` 注入 `dialog` 文本 `"三苏祠怎么走？"`，按内核实跑轨迹：

| 时刻 `t` | 事件 | 说明 |
| --- | --- | --- |
| `0 ms` | `IGNITION_BROADCAST` `sensory:1` | `U=0.85, Θ=0.30` |
| `0 ms` | `SIGNAL_EMITTED` `consciousness:1` | `<thought open="1">`，初始 `U=0.45`，暂被 `Θ` 压制（`sensory+thought` 抬高了门槛） |
| `523 ms` | `IGNITION_BROADCAST` `consciousness:1` | 随感官衰减 `Θ` 回落至 `0.442`，未闭合默念越线广播（`U=0.442`） |
| `600 ms` | `KAPPA_CLOSED` `consciousness:1` | 产出下一句 `volition` 时，接力棒把前驱 `consciousness:1` 的 `κ ← 0` |
| `600 ms` | `IGNITION_BROADCAST` `consciousness:2` | `<volition>` 以 `U=0.60, Θ=0.60` 夺冠广播 |
| `600 ms` | `SIGNAL_EMITTED` `action:1` | `ActionSubsystem` 认领 `VOLITION` 并挂出动作副本 |

## 6. 与其他子系统的交互

- **接收**：感官、记忆、临时意图、长期倾向以及自身未闭合回弹；
- **引发**：`VOLITION` 会被 `ActionSubsystem` 认领执行；`THOUGHT` 与 `VOLITION` 均会被 `MemorySubsystem` 自治编码并联想（未闭合求索型 `THOUGHT` 还可触发内生档案深回想）；`IntentionSubsystem` / `DriveSubsystem` 通过两级本地自治判定监听广播，自主推进保鲜或闭合 `κ ← 0`。

## 7. 可观测性

- **Trace 事件**：`SIGNAL_EMITTED`（`thought` / `volition`）、`IGNITION_BROADCAST`、`KAPPA_CLOSED`、`STREAM_INTERRUPTED`（含 `prefix_len` 与 `prefix`）、`ENVELOPE_UPDATED`、`SIGNAL_REMOVED`。
- **实验台表现**：舞台右下紫色节点 `意识流`（`#A78BFA` / `#7C3AED`）；时间轴「产出」泳道空心圆代表 `thought`、实心方块代表 `volition`；心智长卷分别标为 `<thought>`（斜体）与 `<volition>`（粗体）；衰减蒸发后条目呈现淡出删除线。

## 8. v1 已知局限与待实验问题

- **`TemplateBackend` 是占位模板**：[backends.py](file:///e:/AI/M-Agent/src/m_agent/subsystems/consciousness/backends.py#L26-L52) 不调用真实 LLM；真实行为需用 `--backend llm` 接 `OpenAIStreamBackend` 实验观察。
- **单次生成有 6 句工程上限**：`max_clauses_per_generation=6`（[stream_engine.py](file:///e:/AI/M-Agent/src/m_agent/subsystems/consciousness/stream_engine.py#L23-L30)），这是防失控的工程截断，**不是理论规则**。
- **意识流不能自己创建新的 `EPISODIC_INTENTION`**：v1 中临时意图只能由实验者或轨道注入；“意图从何处自发产生”是待实验讨论的下一步问题。
- **忽略自身已闭合信号**：这是当前的防空转工程约束（对应灰盒 3），未来需用真实 LLM 实验检验是否过度压制了连贯自省。

## 9. 代码索引

- 源码：[stream_engine.py](file:///e:/AI/M-Agent/src/m_agent/subsystems/consciousness/stream_engine.py) · [clause_parser.py](file:///e:/AI/M-Agent/src/m_agent/subsystems/consciousness/clause_parser.py) · [context_pruner.py](file:///e:/AI/M-Agent/src/m_agent/subsystems/consciousness/context_pruner.py) · [backends.py](file:///e:/AI/M-Agent/src/m_agent/subsystems/consciousness/backends.py)
- 真实 LLM 适配器：[llm_stream.py](file:///e:/AI/M-Agent/src/m_agent/adapters/llm_stream.py)
- 测试：[test_invariants.py](file:///e:/AI/M-Agent/tests/test_invariants.py)（不变量 6 与中断/接力棒测试）

