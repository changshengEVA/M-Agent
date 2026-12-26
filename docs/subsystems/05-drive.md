# 05 · 长期倾向子系统（`DriveSubsystem`）

## 1. 定位与职责

`DriveSubsystem` 承载周～月尺度的底色动机与长期未竟关切（如“年底工作还没着落”）。它的稳态张力上限刻意低于临时意图与外部刺激：白天被交互和临时任务自然让渡，只有当外部与短时现场完全沉寂、`Θ(t) → U_floor` 时，才无需任何硬编码定时器自然浮现，并在点火瞬间放电进入小时级慢恢复期。对应架构文档 [§4.6](../architecture/01-system-architecture.md#46-长期倾向--关切子系统drivesubsystem)。

## 2. 产出的信号

默认值定义见 [drive.py](file:///e:/AI/M-Agent/src/m_agent/subsystems/drive.py#L15-L38)：

| `kind` | `p0` | `u0` | 台上 `τP` | 台下 `τκ` | `τR` | `κ` | `fired_count` 初始 | `payload` 字段 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `long_term_drive` | `0.85` | `0.0` | `30 s` (`30,000 ms`) | `30 d` (`2,592,000,000 ms`) | `5.5 h` (`19,800,000 ms`) | `0.22` | `0`（`last_fired_ms = now - last_fired_offset_ms`, `stage_onset_ms = None`） | `text` |

> **关键设计**：初始即处于台下慢回充态（`stage_onset_ms = None`，所以 `P(t) == 0.0`，**未广播前绝不进入 `Stage`、绝不泄露进 LLM Prompt、也不抬高 `Θ(t)`**）；回弹天花板由 `κ(t)`（`τκ = 30 d`）独立承载（`0.22 > U_floor = 0.12`）。一旦在静夜越过 `0.12` 夺冠上台，才会在舞台留痕 `30 s` 供反刍，平息后重新沉回台下。

## 3. 输入通道

- **外部 API**：
  - `add(text, *, kappa=0.24, p0=0.9, tau_p_ms=30d, tau_r_ms=5.5h, last_fired_offset_ms=0)`；
  - `close(signal_id)`：置 `κ ← 0.0` 并通知容器。
- **广播反应（`on_broadcast`）**：监听 `SENSORY_ONSET` / `VOLITION`（排除工具请求），通过两级本地自治门控（`RelevanceScorer` 初筛 + `ClosureJudge` 异步确认达成/取消）自主置 `κ ← 0.0` 并通知容器，零 `closes` ID 依赖。

## 4. 运转流程

![长期倾向子系统慢回充与静夜唤醒流程](../assets/subsystems/05-drive-flow.png)

## 5. 一个典型时间线

> **说明**：示例仅用于说明机制，不是系统必须达成的目标（INV-4，反补 Bug 式拟合）。

挂载 `DriveSubsystem` + `MemorySubsystem(KeywordMemoryStore)`，种子记忆 2 条（无任何外部刺激），在 `t = 0` 添加默认长期倾向 `"年底工作还没着落"` 且 `last_fired_offset_ms = 2 h`，按内核实跑：
- **`0 ms ~ 2.48 h`**：容器只注册**唯一一个** `t_cross` 唤醒句柄，零轮询挂起；
- **`8,942,136 ms`（`+2.4839 h`）**：`U(t)` 慢充越过 `U_floor = 0.1200`，自然触发广播（`U = 0.1200, Θ = 0.1200`）；
- 点火瞬间 `U ← 0`，重新进入 `5.5 h` 慢恢复期，彻底杜绝毫秒级死锁重启；
- 若此时所有关联记忆已进不应期，容器排期的下一次越线在数小时之外；若将 `drive:1` 闭合（`κ ← 0`），容器立即记录 `IDLE_SLEEP` 且 `pending_count() == 0`。

## 6. 与其他子系统的交互

- **引发**：唤醒广播后，`MemorySubsystem` 会联想相关记忆，`ConsciousnessSubsystem` 会产生“又想起：……”默念；
- **接收**：通过两级本地自治门控监听广播总线上的达成证据（实验者也可在实验台或轨道中手动闭合）。

## 7. 可观测性

- **Trace 事件**：`SIGNAL_EMITTED`（`long_term_drive`）、`IGNITION_BROADCAST`、`ENVELOPE_UPDATED`、`KAPPA_CLOSED`、`IDLE_SLEEP`（当无任何回充候选时）。
- **实验台表现**：舞台左下黄色节点 `长期倾向`（`#FBBF24` / `#D97706`）；「挂念·暗流」标签页显示进度条 `U / Θ` 与「闭合」按钮；可用顶栏 `3600×` 或「跳至下一越线点」直接观测静夜唤醒。

## 8. v1 已知局限与待实验问题

- **参数尚未做敏感性分析**：默认 `κ=0.24, τR=5.5h, U_floor=0.12` 是经验建议值，长期多条倾向并存时的竞争节奏需实验验证；
- **不能由内部记忆沉淀自动创建**：v1 中长期倾向只能由启动配置或实验者注入；
- **离线规则判定仅为降级方案**：复杂语义达成/了结判定依赖在线注入的 `EmbeddingRelevanceScorer` 与 `LLMClosureJudge`。

## 9. 代码索引

- 源码：[drive.py](file:///e:/AI/M-Agent/src/m_agent/subsystems/drive.py)
- 测试：[test_invariants.py](file:///e:/AI/M-Agent/tests/test_invariants.py)（不变量 4）
- 内置轨道：[quiet_night.json](file:///e:/AI/M-Agent/src/m_agent/lab/tracks/quiet_night.json)

