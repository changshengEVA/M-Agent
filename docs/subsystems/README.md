# M-Agent v1 子系统机制文档索引

本目录按**实际已落地的 v1 源码**（`src/m_agent/`）逐一说明无意识容器与六个平权异步子系统的运转机制。理论总纲与接口冻结规范见 [01 号架构规范](../architecture/01-system-architecture.md)。

> **唯一通信约定（INV-1）**：六个子系统之间**没有任何直接引用或方法调用**；跨模块交互有且仅有全局广播总线（`BroadcastPacket`）这一条只读通道。

---

## 阅读顺序

1. [00 · 无意识容器与阀门](00-container.md)（运转中枢：`evaluate` 循环、原子点火、`t_cross` 求解、`IDLE_SLEEP`、trace diff 与 `Calibrator` 钩子）
2. [01 · 感官子系统（SensorySubsystem）](01-sensory.md)（外部刺激入口）
3. [02 · 记忆子系统（MemorySubsystem）](02-memory.md)（自治编码、异步向量/关键词检索与条目级不应期）
4. [03 · 意识流子系统（ConsciousnessSubsystem）](03-consciousness.md)（流式状态机、中断续写、念头切片与视野裁剪）
5. [04 · 临时意图子系统（IntentionSubsystem）](04-intention.md)（分钟～小时级未竟任务、在途保鲜与线索点火）
6. [05 · 长期倾向子系统（DriveSubsystem）](05-drive.md)（周～月级底色驱力与静夜自然唤醒）
7. [06 · 动作子系统（ActionSubsystem）](06-action.md)（仅认领 `VOLITION` 与动作副本维护）

---

## 公共信号包络（`SignalEnvelope`）

所有子系统向舞台投放的信号共享同一数据结构，定义见 [signals.py](file:///e:/AI/M-Agent/src/m_agent/contracts/signals.py#L22-L39)：

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `signal_id` | `str` | 唯一标识，由 `BaseSubsystem._next_id()` 生成，格式 `"{source}:{seq}"` |
| `source` | `str` | 所属子系统名称（如 `"sensory"`、`"consciousness"`） |
| `kind` | `SignalKind` | 信号模态：`sensory_onset` / `memory_echo` / `efference_copy` / `thought` / `volition` / `episodic_intention` / `long_term_drive` / `custom` |
| `onset_ms` | `int` | 当前活跃起点（单调毫秒）；推进刷新或线索重武装时会更新 |
| `p0` | `float` | 初始在场痕迹强度 `[0, 1]` |
| `u0` | `float` | 首次广播前的初始竞选张力 `[0, 1]` |
| `tau_p_ms` | `float` | 台上工作记忆在场痕迹衰减时间常数（ms，`> 0`） |
| `tau_r_ms` | `float` | 广播放电后的不应期恢复时间常数（ms，`> 0`） |
| `kappa` | `float` | 动态未闭合挂念系数 `[0, 1]`；`0` 表示一次性报信/已闭合，放电后不再回充 |
| `tau_kappa_ms` | `float \| None` | 台下挂念衰减时间常数（ms；为 `None` 时默认复用 `tau_p_ms`，临时意图为 `2h`，长期倾向为 `30d`） |
| `stage_onset_ms` | `int \| None` | 最近一次赢得广播真正上台的时刻（伴随动作副本生于台上）；为 `None` 时 `P(t) == 0.0` |
| `payload` | `Any` | 可 JSON 序列化的 Mapping，约定至少含 `"text": str`（广播时被 `MappingProxyType` 冻结） |
| `fired_count` | `int` | 已被容器广播放电的次数 |
| `last_fired_ms` | `int \| None` | 最近一次广播放电时刻（ms） |

---

## 核心动力学三公式

实现见 [dynamics.py](file:///e:/AI/M-Agent/src/m_agent/core/dynamics.py)，默认参数 `ValveParams(u_floor=0.12, beta=0.20, theta_max=0.78, p_min=0.02)`：

1. **台上在场痕迹 `P_i(t)`**（仅在赢得广播激活 `stage_onset_ms` 后演化；未上台者恒为 `0`，决定是否驻留 `Stage` 快照）：
   $$P_i(t) = \begin{cases} p_0 \cdot \exp\!\left(-\dfrac{\max(0,\, t - t_{\text{stage}})}{\tau_P}\right), & t_{\text{stage}} \neq \varnothing \\ 0, & t_{\text{stage}} = \varnothing \end{cases}$$

2. **台下挂念张力 `κ_i(t)`**（管回弹天花板，闭合时置 `kappa ← 0` 立即归零）：
   $$\kappa_i(t) = \kappa_0 \cdot \exp\!\left(-\frac{\max(0,\, t - t_{\text{onset}})}{\tau_\kappa}\right)$$
   当包络综合存活度 `vitality(t) = max(P_i(t), κ_i(t), U_i(t) if 未放电) <= P_min = 0.02` 时，在 `observe_envelopes` 时被惰性回收。

3. **竞选张力 `U_i(t)`**（决定是否赢得聚光灯触发广播）：
   - 首次充放电/慢充锚定前（`last_fired_ms is None`）：
     $$U_i(t) = u_0 \cdot \exp\!\left(-\frac{\max(0,\, t - t_{\text{onset}})}{\tau_\kappa}\right)$$
   - 放电或慢充锚定之后（`last_fired_ms is not None`）：
     $$U_i(t) = \kappa_i(t) \cdot \left(1 - \exp\!\left(-\frac{\max(0,\, t - t_{\text{fire}})}{\tau_R}\right)\right)$$
   - 若 $\kappa_0 \le 0$，放电后 $U_i(t) \equiv 0$（绝不重播）。

4. **无状态实时门槛 `Θ(t)`**（彻底移除 `include_in_short_stage` 特判）：
   $$\Theta(t) = \min\!\left(\Theta_{\max},\; U_{\text{floor}} + \beta \sum_{j:\, P_j(t) > P_{\min}} P_j(t)\right)$$

---

## 信号生命周期总览

![信号生命周期总览](../assets/subsystems/signal-lifecycle.png)

