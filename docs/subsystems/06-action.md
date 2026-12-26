# 06 · 动作子系统（`ActionSubsystem`）

## 1. 定位与职责

`ActionSubsystem` 是主体对外产生言行副作用与执行异步工具调用的唯一出口，执行严格的模态过滤：**只认领 `SignalKind.VOLITION` 广播**，忽略所有内部 `THOUGHT`（从而让“只思考不开口的合法沉默”成为默认能力）。根据 `payload["tool"]` 分流：
- 无 `tool`（普通对外说话）：调用输出回调 `sink`，挂出 `（动作副本）正在说出：…`；
- 有 `tool`（真实外部异步工具执行，如 `clock`、`gmail_recent` / `gmail_search` 等；记忆检索与巩固已回归 `MemorySubsystem` 内生机制）：不进入说话列表，挂出 `（动作副本）正在调用工具[tool]：…`，通过 `ctx.spawn` 异步执行已注册工具，完成后经 `tool_result_sink` 回流至 `SensorySubsystem`（`channel="tool"`）。

输出后立刻在舞台挂出高在场、极低张力的 `EFFERENCE_COPY` 动作副本，让当前现场知道“我刚刚正在做什么”。对应架构文档 [§4.4](../architecture/01-system-architecture.md#44-执行--动作子系统actionsubsystem)。

## 2. 产出的信号

默认值定义见 [action.py](file:///e:/AI/M-Agent/src/m_agent/subsystems/action.py#L26-L56)：

| `kind` | `p0` | `u0` | `τP` | `τR` | `κ` | 计入短时现场 | `payload` 字段 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `efference_copy` | `0.85` | `0.04`（`< U_floor=0.12`） | 说话 `6000 ms` / 工具在途 `30000 ms`（完成即撤下） | `1000 ms` | `0.0` | 说话：`text`（`（动作副本）正在说出：…`）, `spoken_text`, `focus_id`；工具：`text`（`（动作副本）正在调用工具[tool]：…`）, `tool`, `tool_input`, `focus_id`（伴随动作副本生于台上：`stage_onset_ms = now`） |

> `u0 = 0.04 < U_floor`：顺利执行时**绝不抢夺聚光灯**，仅以高 `P`（初始贡献 `+0.17` 到 `Θ`）留在舞台上形成刚说完话时的自然话头压制。

## 3. 输入通道

- **外部配置**：
  - `set_sink(sink)`：注入动作输出回调 `sink(text, meta)`。在实验台 `LabSession` 中，`sink` 把动作写入 trace `ACTION_OUTPUT`（工具调用额外携带 `"tool": tool_name`）。
  - `set_tool_result_sink(sink)`：注入异步工具结果回流回调 `sink(tool_name, result_text, meta)`。实验台中转入 `SensorySubsystem.ingest(..., channel="tool")`，与其他感官刺激平权参与舞台联想、线索触发与情景记忆巩固。
  - `register_tool(name, handler)`：注册同步或异步工具函数 `handler(text, meta) -> Awaitable[str | None] | str | None`；实验台默认注册时钟工具 `"clock"`（见 [clock_tool.py](file:///e:/AI/M-Agent/src/m_agent/adapters/clock_tool.py)）以及 Gmail 只读工具组 `"gmail_recent"` / `"gmail_search"` / `"gmail_read"` / `"gmail_thread"`（懒加载 OAuth 2.0 授权，详见 [gmail.py](file:///e:/AI/M-Agent/src/m_agent/adapters/gmail.py)）。
- **广播反应（`on_broadcast`）**：
  - `packet.focus.kind != SignalKind.VOLITION` → 直接返回；
  - `packet.focus.kind == SignalKind.VOLITION` 且无 `tool` → 记录到 `self.outputs`、调用 `sink`、发射说话 `EFFERENCE_COPY`；
  - `packet.focus.kind == SignalKind.VOLITION` 且有 `tool` → 记录到 `self.tool_calls`、调用 `sink(..., {**meta, "tool": tool_name})`、发射工具 `EFFERENCE_COPY`，并在 `ctx.spawn` 中异步执行对应 handler，异常捕获后仍经 `tool_result_sink` 回传可读错误信息。

## 4. 运转流程

![动作子系统模态过滤与动作副本流程](../assets/subsystems/06-action-flow.png)

## 5. 一个典型时间线

> **说明**：示例仅用于说明机制，不是系统必须达成的目标（INV-4，反补 Bug 式拟合）。

一条 `VOLITION` 在 `0 ms` 广播后生成的 `EFFERENCE_COPY`（`p0=0.85, u0=0.04, τP=6000ms`）按 [dynamics.py](file:///e:/AI/M-Agent/src/m_agent/core/dynamics.py) 实算：

| 时刻 `t` | `P(t)` | `U(t)` | 对 `Θ(t)` 的额外贡献（`β·P`） |
| --- | --- | --- | --- |
| `0 ms` | `0.8500` | `0.0400` | `+0.1700` |
| `3000 ms` | `0.5156` | `0.0243` | `+0.1031` |
| `6000 ms` | `0.3127` | `0.0147` | `+0.0625` |
| `12000 ms` | `0.1150` | `0.0054` | `+0.0230` |
| `22498 ms` | `0.0200` | `0.0009` | `0.0000`（回收） |

## 6. 与其他子系统的交互

- **接收**：仅认领来自 `ConsciousnessSubsystem` 的 `VOLITION`；
- **引发**：`EFFERENCE_COPY` 在接下来的 `22.5 s` 内留在 `Stage` 快照中，一方面抬高 `Θ` 挡住说话后的微弱杂音，另一方面让下一轮意识流知道自己刚说过什么。

## 7. 可观测性

- **Trace 事件**：`ACTION_OUTPUT`（由 `LabSession` sink 写入）、`SIGNAL_EMITTED`（`efference_copy`）、`SIGNAL_REMOVED`。
- **实验台表现**：舞台左上玫红节点 `动作`（`#FB7185` / `#E11D48`）；心智长卷记为 `▶ 对外说出：…`；由于 `U < U_floor`，在柱状图上几乎始终贴近底部而 `P` 柱较高。

## 8. v1 已知局限与待实验问题

- **仅支持文本输出**：尚未对接外部壳（如 Open-LLM-VTuber TTS / Live2D）或真实工具执行器；
- **没有“执行受阻 / 动作失败”回流**：一旦 `VOLITION` 广播即视为瞬间说出，没有在途动作维持与中途被打断/失败回传；
- **没有重传入自听**：自己说出的内容不会再经 `SensorySubsystem` 回到舞台（留给 v2 `world_sync`）。

## 9. 代码索引

- 源码：[action.py](file:///e:/AI/M-Agent/src/m_agent/subsystems/action.py)
- 接入点：[session.py](file:///e:/AI/M-Agent/src/m_agent/lab/session.py)
- 测试：[test_invariants.py](file:///e:/AI/M-Agent/tests/test_invariants.py) · [lab_smoke.py](file:///e:/AI/M-Agent/scripts/lab_smoke.py)

