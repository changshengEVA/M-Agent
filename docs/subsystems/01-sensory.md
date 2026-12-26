# 01 · 感官子系统（`SensorySubsystem`）

## 1. 定位与职责

`SensorySubsystem` 是外部物理事件进入无意识舞台的唯一入口，负责把不同通道的瞬态刺激封装为标准 `SENSORY_ONSET` 信号包络并通知容器重新评估阀门。对应架构文档 [§4.2](../architecture/01-system-architecture.md#42-流式感官子系统sensorysubsystem)。

## 2. 产出的信号

默认值定义见 [sensory.py](file:///e:/AI/M-Agent/src/m_agent/subsystems/sensory.py#L12-L44)：

| `kind` | `channel` | `p0` | 默认 `u0` | 默认 `τP` | `τR` | `κ` | 计入短时现场 | `payload` 字段 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `sensory_onset` | `"dialog"` | `0.90` | `0.85` | `6000 ms` | `1000 ms` | `0.0` | `True` | `text`, `channel` |
| `sensory_onset` | `"env"` | `0.90` | `0.62` | `5000 ms` | `1000 ms` | `0.0` | `True` | `text`, `channel` |
| `sensory_onset` | `"work"` | `0.90` | `0.80` | `6000 ms` | `1000 ms` | `0.0` | `True` | `text`, `channel` |
| `sensory_onset` | `"other"`（兜底） | `0.90` | `0.70` | `6000 ms` | `1000 ms` | `0.0` | `True` | `text`, `channel` |

所有参数 `u0 / p0 / tau_p_ms` 均可在调用 `ingest()` 时按需显式覆盖。因为 `κ = 0.0`，感官脉冲**最多只会触发一次广播放电**；广播后仅保留衰减中的 `P(t)` 作为短时现场底色并抬高 `Θ(t)`。

四类预设通道围绕阀门封顶上限 `Θ_max = 0.78` 做显著度分层，各自含义如下：

- `"dialog"`（外部对话输入，`u0 = 0.85 > 0.78`）：直接面向主体的交互言语（`ingest()` 默认通道），满载时仍可刺穿门槛触发回应或流式打断；在离线占位后端 `TemplateBackend` 中也是唯一默认触发外显 `<volition>` 回应的通道。
- `"work"`（工作区关键反馈 / 报错刺激，`u0 = 0.80 > 0.78`）：对应实验台 `work_error` 等高显著异常警报，同样可刺穿满载门槛，同刻优先级略低于直接对话。
- `"env"`（普通环境变化脉冲，`u0 = 0.62 < 0.78, τP = 5000 ms`）：周围非定向背景动静（如喇叭声、风扇加速），闲时可被感知，忙时会被实时高门槛侧向抑制挡在台下，且衰减更快。
- `"other"`（未分类 / 自定义通道兜底，`u0 = 0.70 < 0.78`）：传入未知 `channel` 名称时的回退预设。

> **架构定位说明**：这 4 类 `channel` **仅是 v1 纯文本实验台与离线单测用于模拟不同显著度档位的临时场景预设（工程脚手架），并非理论规范中的正式感官模态分类**。无意识容器内核（`core/`）完全不读取 `channel`，仅依据归一化后的 `(P, U, κ)` 物理量参与竞选。

## 3. 输入通道

- **外部 API**：`ingest(text, channel="dialog", *, u0=None, p0=0.9, tau_p_ms=None) -> SignalEnvelope`。
- **广播反应**：不覆写 `on_broadcast`，收到广播时什么都不做（纯输入源）。

## 4. 运转流程

![感官子系统运转流程](../assets/subsystems/01-sensory-flow.png)

## 5. 一个典型时间线

> **说明**：示例仅用于说明机制，不是系统必须达成的目标（INV-4，反补 Bug 式拟合）。

单条 `dialog` 脉冲（`p0=0.90, u0=0.85, τP=6000ms`，无其他短时信号）按 [dynamics.py](file:///e:/AI/M-Agent/src/m_agent/core/dynamics.py) 实算：

| 时刻 `t` | `P(t)` | 若未放电的 `U(t)` | 自身抬高的门槛 `Θ(t)` |
| --- | --- | --- | --- |
| `0 ms` | `0.9000` | `0.8500` | `0.3000` |
| `2000 ms` | `0.6449` | `0.6091` | `0.2490` |
| `6000 ms` | `0.3311` | `0.3127` | `0.1862` |
| `12000 ms` | `0.1218` | `0.1150` | `0.1444` |
| `22840 ms` | `0.0200` | `0.0189` | `0.1200`（回收） |

若它在 `0 ms` 已夺冠放电，则 `U` 永久为 `0`，但在接下来的 `22.84 s` 内依然贡献最多 `+0.18` 的侧向抑制门槛并驻留 `Stage` 快照。

## 6. 与其他子系统的交互

感官子系统只往舞台投放 `SENSORY_ONSET` 广播：
- `ConsciousnessSubsystem` 看到后会启动（或中断续写）流式生成；
- `MemorySubsystem` 会自治编码该文本并异步检索关联记忆；
- `IntentionSubsystem` 会检查是否命中某条带 `cue` 的潜伏意图关键词；
- `ActionSubsystem` 会忽略它（非 `VOLITION`）。

## 7. 可观测性

- **Trace 事件**：`SIGNAL_EMITTED`、`IGNITION_BROADCAST`（若夺冠）、`ENVELOPE_UPDATED`（放电后）、`SIGNAL_REMOVED`（`P ≤ 0.02` 回收）。
- **实验台表现**：舞台上方青色节点 `感官`（`#22D3EE` / `#0891B2`）亮起并标注实时 `U / P`；时间轴「输入」泳道出现菱形标记；心智长卷记为 `外部 · 对话 / 环境 / 工作区报错`。

## 8. v1 已知局限与待实验问题

- **重传入（reafference）未接入**：v1 没有把主体自己说出的话重新作为 `SENSORY_ONSET` 回流舞台，目前只靠 `ActionSubsystem` 的 `EFFERENCE_COPY` 留痕；完整重传入与预期抵消留待 v2 `world_sync`。
- **只有文本通道**：尚未接入语音 VAD、视觉帧或真实外部系统事件流；环境随机事件仅由实验台 `RandomEnvTrack` 在 07–23 时生成。
- **物理模态与显著度混装（实验台预设向下泄漏）**：真实感官模态（听觉、视觉、系统事件）与信号紧迫度 `u0` 本质正交；当前在 [sensory.py](file:///e:/AI/M-Agent/src/m_agent/subsystems/sensory.py) 内置 `dialog / work / env / other` 属于实验台演示场景预设，后续演进应按架构规范 [§5.1](../architecture/01-system-architecture.md#51-开源平权子系统接入契约) 拆分为各自独立的流式多模态传感器平权插件（如语音 VAD、视觉变化边缘检测），由各传感器根据物理变化幅度动态计算 `u0` 发射 `SENSORY_ONSET`，并配合 v2 `world_sync`（`PreValveCalibrator`）完成习惯化抵消与预期违背残差注入。
- **迈向真实视听模态尚待解决的契约问题**：
  1. 下游模块（`ContextPruner`、`MemorySubsystem`、`IntentionSubsystem`）目前强耦合于纯文本 `payload["text"]`，后续需决定采用“台下转译文本”还是“原生多模态载荷上台”；
  2. 视觉持续静态场景需要与瞬态变化脉冲分离（仅对变化边缘激活 `stage_onset_ms`，静态背景不持续垫高 `Θ(t)`）；
  3. 连续流式语音/视觉识别需支持同一感官包络的渐进增量更新。

## 9. 代码索引

- 源码：[sensory.py](file:///e:/AI/M-Agent/src/m_agent/subsystems/sensory.py) · 基类：[base.py](file:///e:/AI/M-Agent/src/m_agent/subsystems/base.py)
- 测试：[test_invariants.py](file:///e:/AI/M-Agent/tests/test_invariants.py)（不变量 1、2、5、6）

