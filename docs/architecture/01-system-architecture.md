# M-Agent 第一版技术架构规范（v1.0）

> **文件编号**：01 号正式技术架构文档  
> **版本**：v1.0（第一版工程实现基准）  
> **日期**：2026 年 12 月  
> **分支**：`world-sync`  
> **理论基准**：[M-Agent 极简主体认知理论（v1.0）](../reference/m-agent-theory-v1.pdf)（双变量信号详细推导另见 [P-U 动力学专题导读](../reference/p-u-dynamics-guide.pdf)）  
> **思想演进记录**：[阶段一](../reference/stage-1.md) · [阶段二](../reference/stage-2.md) · [阶段三](../reference/stage-3.md) · [阶段四](../reference/stage-4.md)  
> **定位**：面向 `src/m_agent/` 核心运行时落地的正式系统架构与接口契约规范。本版彻底消解早期过渡稿中的悬空灰盒与固定频率轮询切帧，确立**无意识基础设施容器 + 双变量 `(P, U, κ)` 动力学 + 无状态实时门槛阀门 `Θ(t)` + 舞台内平权流式意识模块**的完整工程闭环。

![M-Agent 第一版技术架构总图（v1.0）](../assets/m-agent-architecture-v1.0.png)

---

## 第 1 章　架构设计总纲与硬性不变量

### 1.1 系统架构定位

M-Agent 是一个**去中心化主体认知运行时（Decentralized Subject Cognitive Runtime）**。与将大语言模型（LLM）置于系统顶层充当“任务编排器”或“全局事务总管”的主流 Agent 架构不同，M-Agent 在工程上严格实施以下结构反转：

1. **无意识容器为底层宿主**：由 `UnconsciousContainer` 统一承载单调物理时间 `Δt`、各子系统暂存信号的自然衰减与充放电演化、无状态实时门槛竞选，以及全局广播分发。
2. **当代 LLM 为舞台内平权模块**：意识流模块（`ConsciousnessSubsystem`）嵌于容器内部，不持有全局工具调度表，亦无权绕过广播总线直接读写任何其他子系统的私有状态。
3. **事件与阈值交叉驱动**：系统在无外部刺激且内部无信号越过门槛时保持**零轮询彻底休眠**；在日常交互或内部长程张力越线时，则通过按需全局广播 `(Focus, Stage)` 驱动近连续意识流、异步记忆联想与外显言行闭环。

### 1.2 四条架构级硬红线（System Invariants）

所有核心模块与外部扩展子系统的代码实现，必须无条件满足以下四条架构不变量：

| 编号 | 架构红线 | 工程约束定义 |
| --- | --- | --- |
| **INV-1** | **唯一总线与零越权红线** | 跨子系统协同**有且仅有**全局广播总线 `BroadcastBus` 一条合法通路。广播载荷 `BroadcastPacket` 必须为不可变（Frozen）只读快照；严禁任何模块持有其他子系统的可变状态引用或跨模块直接修改他方信号的未闭合系数 `kappa`。 |
| **INV-2** | **连续时间 `Δt` 与虚实同构红线** | 严禁任何容器组件或子系统直读裸系统时钟（如 `time.time()` / `asyncio.get_event_loop().time()`）或绑定离散采样帧号。一切时间读取与延时排期必须经由注入的 `RuntimeContext` 完成，确保在相同时间戳输入序列下，虚拟时钟（`VirtualClock`）与真实时钟（`RealTimeClock`）产生严格一致的闭环轨迹。 |
| **INV-3** | **按需快照与零固定轮询红线** | 废弃固定周期（如 `100ms`）轮询切帧器。PSS（现时主体态，`Stage`）仅在任一信号竞选张力越过实时门槛的点火时刻 `t*` 按需只读采样生成，且采样行为对子系统内部暂存**零销毁、零清空**。 |
| **INV-4** | **机制先行与反“补 Bug 式拟合”红线** | 容器层只实现普适物理动力学法则。研究文档与测试中的日常心理场景（如问路打断、静夜思绪、失言自纠）**仅作检验公理自洽性的探针，绝非系统必须硬性拟合的业务指标**；严禁为迎合特定例子在容器或公共契约层写入业务 `if-else` 特判、硬编码唤醒定时器或显式事务挂起/恢复表。 |

---

## 第 2 章　核心数据契约与双变量动力学引擎

### 2.1 双变量信号数学模型

每条投放到舞台暂存区（`observe`）的信号 $i$，由产生时刻 $t_0$（毫秒）起在连续物理时间 $t \ge t_0$ 上同步演化两个正交物理量与一个本地动态闭合开关：

1. **在场痕迹 $P_i(t) \in [0, 1]$（Presence）**：刻画信号在当前短时现场的驻留清晰度，决定其是否进入广播背景快照 `Stage`：

   $$P_i(t) = P_{i,0} \cdot \exp\!\left(-\frac{t - t_0}{\tau_{P,i}}\right)$$

   当 $P_i(t) \le P_{\min}$（默认截断下限如 `0.02`）时，该信号被视为已自然衰减蒸发，可由所属子系统惰性回收。

2. **竞选张力 $U_i(t) \in [0, 1]$（Urgency）**：刻画信号在此刻抢夺聚光灯 `Focus` 触发全局广播的迫切程度：
   - **首次广播前**（`fired_count == 0`）：信号携带初始脉冲张力随自身痕迹包络平滑演化（防止未能立刻夺冠的瞬时突发信号永久悬停高位）：

     $$U_i(t) = U_{i,0} \cdot \exp\!\left(-\frac{t - t_0}{\tau_{P,i}}\right)$$

   - **赢得广播瞬间**（$t = t_{\text{fire}}$）：容器触发**广播放电**，令 $U_i(t_{\text{fire}}^+) \leftarrow 0$，记录 `last_fired_ms = t_fire` 且 `fired_count += 1`。
   - **放电之后**（`fired_count >= 1`, $t > t_{\text{fire}}$）：张力受当前在场痕迹包络与不应期恢复因子共同约束：

     $$U_i(t) = \kappa_i(t) \cdot P_i(t) \cdot \left(1 - \exp\!\left(-\frac{t - t_{\text{fire}}}{\tau_{R,i}}\right)\right)$$

3. **动态未闭合挂念开关 $\kappa_i(t) \in [0, 1]$（Unclosed Tension Factor）**：
   - 对于一次性报信事件（感官输入、动作副本、已闭合陈述念头、单次记忆回声），初始化即满足 $\kappa_i = 0$，故首次广播放电后 $U_i(t) \equiv 0$，绝不二次重播，仅保留 $P_i(t)$ 在背景中自然淡出。
   - 对于悬而未决的事项（未闭合疑问念头、长期未竟关切），初始化 $\kappa_i > 0$；一旦所属子系统判定事项已交棒推进或已达成闭合，在子系统内部将 $\kappa_i(t) \leftarrow 0$，即使此时 $P_i(t)$ 仍处高位（不失忆），$U_i(t)$ 亦立即永久锁死为 `0`（不重播）。

```mermaid
stateDiagram-v2
    [*] --> Armed: 子系统产出信号 (t0, P0, U0, κ)
    Armed --> Discharged: 越过实时门槛 Θ(t*) 夺冠广播 (U ← 0, 记录 t_fire)
    Armed --> Evaporated: 未能夺冠且 P(t) <= P_min 自然消散
    Discharged --> Recharging: κ(t) > 0 经不应期 τ_R 受限回充
    Discharged --> PassiveTrace: κ(t) == 0 仅留痕迹 P(t) 驻留 Stage
    Recharging --> Discharged: 再次越过 Θ(t*) 触发回弹广播
    Recharging --> PassiveTrace: 话头交棒或达成消解令 κ(t) ← 0
    Recharging --> Evaporated: 长时被打断致包络 P(t) <= P_min
    PassiveTrace --> Evaporated: P(t) <= P_min 彻底淡出舞台
    Evaporated --> [*]
```

### 2.2 核心接口契约定义（`m_agent.contracts`）

以下为系统层冻结的核心类型与协议契约（Python 3.10+ 规范描述）：

```python
from __future__ import annotations
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Protocol


class CancelHandle(Protocol):
    def cancel(self) -> None: ...


class RuntimeContext(Protocol):
    """统一物理时间与事件调度上下文（支持虚拟时钟与真实时钟无缝替换）。"""

    def now_ms(self) -> int:
        """返回单调递增物理毫秒时刻。"""
        ...

    def schedule_at(self, target_ms: int, callback: Callable[[], None]) -> CancelHandle:
        """在指定单调时刻触发单次回调。"""
        ...

    def notify_signal_changed(self) -> None:
        """子系统新增信号或更新内部信号（如 κ <- 0）时通知容器立即重评估阀门。"""
        ...

    def spawn(self, coro: Coroutine[Any, Any, Any]) -> CancelHandle:
        """在当前运行时钟上启动非阻塞后台协程。"""
        ...

    def sleep(self, ms: int) -> Awaitable[None]:
        """时钟感知延时；子系统协程唯一合法的等待原语（INV-2）。"""
        ...


class SignalKind(str, Enum):
    SENSORY_ONSET = "sensory_onset"          # 外部物理变化或自身外显重传入刺激
    MEMORY_ECHO = "memory_echo"              # 异步记忆检索回声
    EFFERENCE_COPY = "efference_copy"        # 进行中或刚完成的外显动作副本
    THOUGHT = "thought"                      # 意识流内部默念（不触发外显动作）
    VOLITION = "volition"                    # 意识流外显言行意向（由动作子系统认领）
    EPISODIC_INTENTION = "episodic_intention"  # 临时意图 / 近期在途任务（分钟~小时级）
    LONG_TERM_DRIVE = "long_term_drive"      # 长期计划 / 未竟关切（周~月级）
    CUSTOM = "custom"                        # 开源扩展插件自定义信号


@dataclass
class SignalEnvelope:
    """子系统内部持有并暴露给容器采样器的信号动力学包络。"""

    signal_id: str
    source: str
    kind: SignalKind
    onset_ms: int
    p0: float                            # 初始在场度 [0.0, 1.0]
    u0: float                            # 首次广播前初始张力 [0.0, 1.0]
    tau_p_ms: float                      # 台上工作记忆在场痕迹衰减时间常数 (> 0)
    tau_r_ms: float = 1000.0             # 放电后不应期恢复时间常数 (> 0)
    kappa: float = 0.0                   # 动态未闭合挂念系数 [0.0, 1.0]
    tau_kappa_ms: float | None = None    # 台下挂念衰减时间常数（None 时复用 tau_p_ms；意图 2h、倾向 30d）
    stage_onset_ms: int | None = None    # 最近一次赢得广播真正上台的时刻（None 表示未上台，P(t) == 0.0）
    payload: Any = None                  # 冻结语义载荷（建议为不可变映射或值对象）
    fired_count: int = 0
    last_fired_ms: int | None = None


@dataclass(frozen=True)
class StageItemSnapshot:
    """广播包中携带的单条只读现场快照（剥离可变动力学句柄，防止跨模块越权篡改）。"""

    signal_id: str
    source: str
    kind: SignalKind
    onset_ms: int
    presence_p: float
    is_unclosed: bool                    # 只读布尔投影：kappa > 0
    payload: Any


@dataclass(frozen=True)
class BroadcastPacket:
    """全局广播总线唯一投递载荷（完全不可变）。"""

    broadcast_id: int
    timestamp_ms: int
    threshold_theta: float
    focus: StageItemSnapshot
    focus_urgency_u: float
    stage: tuple[StageItemSnapshot, ...]


class Subsystem(Protocol):
    """所有舞台内平权异步子系统的最小公共契约。"""

    @property
    def name(self) -> str: ...

    def observe_envelopes(self, now_ms: int) -> list[SignalEnvelope]:
        """返回当前尚在有效生命周期内的信号列表（容器仅读取演化值并在夺冠时执行容器级放电）。"""
        ...

    def on_broadcast(self, packet: BroadcastPacket, ctx: RuntimeContext) -> None:
        """非阻塞接收全局广播；耗时操作必须在子系统内部启动异步后台任务。"""
        ...

    # 可选生命周期钩子：容器在注册子系统时若检测到 bind(ctx) 则自动注入 RuntimeContext。
    # def bind(self, ctx: RuntimeContext) -> None: ...


class StreamingConsciousness(Subsystem, Protocol):
    """舞台内流式自回归意识模块的扩展接收契约。"""

    @property
    def is_streaming(self) -> bool: ...

    def on_interrupt_broadcast(self, packet: BroadcastPacket, ctx: RuntimeContext) -> None:
        """流式自回归生成中途接收高显著新广播，低延迟内联拼接并无缝续写。"""
        ...
```

---

## 第 3 章　无意识基础设施容器运行时（`m_agent.core`）

### 3.1 无状态实时门槛竞选阀门（`CompetitionValve`）

容器阀门本身**不维护任何跨时刻的阈值衰减状态变量**，任意时刻 $t$ 的准入门槛 $\Theta(t)$ 完全由当前**已上台且未退潮**的在场痕迹（$P_j(t) > P_{\min}$）实时现算——不再需要 `include_in_short_stage` 布尔特判：

$$\Theta(t) = \min\!\left(\Theta_{\max},\; U_{\text{floor}} + \beta \sum_{j \in \mathcal{A}_{\text{short}}(t)} P_j(t)\right)$$

其中各工程参数职责如下：

- **`U_floor`（静默底噪门槛，默认建议值 `0.12`）**：外部归零且短时现场完全退潮（$\sum P_j = 0$）时的最低点火线，防止极微弱数值残余触发无意义广播。
- **`beta`（侧向抑制增益系数，默认建议值 `0.18 ~ 0.25`）**：当正在进行对话或连续动作时，近期感官与动作副本的高 $P_j(t)$ 将 $\Theta(t)$ 实时托高，在句间换气空隙（此时瞬时 $U$ 均已放电为 `0`）挡住后台微弱回弹与碎音干扰；当交互结束、短时痕迹 $P_j(t)$ 自然退潮时，$\Theta(t)$ 同步自动回落至 `U_floor`。
- **`Theta_max`（非封顶安全上限，默认建议值 `0.78 < 1.0`）**：确保即使现场极其繁忙，高危突发刺激或高冲突纠错信号（$U_0 \in [0.85, 1.0]$）依然能够刺穿门槛实施紧急打断。

> **台下潜伏与台上余音解耦**：`EPISODIC_INTENTION`（$\tau_\kappa = 2\text{h}$）与 `LONG_TERM_DRIVE`（$\tau_\kappa = 30\text{d}$）在未赢得广播前 `stage_onset_ms = None`，台上在场度 $P_i(t) \equiv 0$——既不会抬高 $\Theta(t)$，也不会未广播就泄漏进 `Stage`；仅当其 $U_i(t)$ 越过 $\Theta(t)$ 夺冠上台时才激活 $\tau_P = 30\text{s}$ 的短时工作记忆余音。

### 3.2 零轮询自适应越线唤醒调度器（`CrossingScheduler`）

为在不引入 `100ms` 轮询定时器的前提下精确捕捉连续曲线越线事件（例如静夜 `01:36` 长程倾向慢充越过 `U_floor`，或打断结束后 `Θ(t)` 退潮与回弹曲线 `U_i(t)` 相交），容器采用**事件即时评估 + 最早交叉点单次定时唤醒**的双模调度算法：

1. **即时评估路径**：每当任一子系统调用 `ctx.notify_signal_changed()`（如新感官输入到达、异步记忆检索完成、意识产出一个新念头落点、或某信号 `kappa <- 0`），容器立即在当前时刻 `now = ctx.now_ms()` 执行阀门评估。
2. **最早越线时刻预测路径**：若当前时刻不满足点火条件（$\max_i U_i(\text{now}) \le \Theta(\text{now})$），容器扫描所有尚具潜在越线能力的活跃候选信号（即未广播过的残留信号，或 `kappa > 0` 且包络上限 $\kappa_i P_i(\text{now}) > U_{\text{floor}}$ 的回充信号）：
   - 若不存在此类候选信号（例如外部静默且所有未闭合项均已解决或处于极低包络）：容器**不注册任何定时器**，进程进入零开销挂起等待外部 I/O。
   - 若存在候选信号：由于 $g(t) = \max_i U_i(t) - \Theta(t)$ 由确定性初等指数项构成，求解器在未来有限窗口内定位最早零点 $t_{\text{cross}}$（$g(t_{\text{cross}}) = 0^+$），取消旧唤醒句柄并仅注册**唯一一个** `ctx.schedule_at(t_cross, evaluate)` 单次回调。在 `VirtualClock` 测试模式下，虚拟时钟可直接一步跃迁至 $t_{\text{cross}}$，毫秒级跑完跨昼夜的 24 小时连续动力学仿真。

```mermaid
sequenceDiagram
    participant Sub as "平权子系统"
    participant Ctx as "RuntimeContext / Clock"
    participant Con as "UnconsciousContainer"
    participant Bus as "BroadcastBus"
    participant LLM as "ConsciousnessSubsystem"

    Sub->>Ctx: 写入新信号并调用 notify_signal_changed()
    Ctx->>Con: 触发即时评估 evaluate(now_ms)
    Con->>Con: 计算全场 P_i(now), U_i(now) 与实时门槛 Θ(now)
    alt max U_i(now) > Θ(now) 满足点火条件
        Con->>Con: 冻结 Stage 快照并将胜出信号放电 U_i* ← 0
        Con->>Bus: 投递不可变 BroadcastPacket(Focus, Stage)
        par 异步非阻塞扇出
            Bus-->>Sub: on_broadcast(packet, ctx)
            Bus-->>LLM: 流式生成中调 on_interrupt_broadcast() / 空闲调 on_broadcast()
        end
        Con->>Con: 重算下一最早越线时刻 t_cross
        Con->>Ctx: 注册唯一单次唤醒 schedule_at(t_cross)
    else 当前无信号越过 Θ(now)
        Con->>Con: 求解最早越线时刻 t_cross (无候选则休眠)
        opt 存在潜在回弹越线点
            Con->>Ctx: 更新单次唤醒 schedule_at(t_cross)
        end
    end
```

### 3.3 单次点火的原子事务顺序

当容器在时刻 $t^*$ 判定胜出信号 $i^* = \arg\max_i U_i(t^*)$ 满足 $U_{i^*}(t^*) > \Theta(t^*)$ 时，必须严格按以下原子顺序执行，防止重入竞态：

1. **采样冻结**：遍历全部注册子系统，将满足 $P_j(t^*) > P_{\min}$ 的信号映射为不可变 `StageItemSnapshot` 元组（按 `presence_p` 降序排列），并提取胜出项快照 `focus`。
2. **容器级放电**：在派发任何回调之前，立即将胜出信号包络执行放电状态跃迁（`fired_count += 1`、`last_fired_ms = t_star`，使 $U_{i^*}(t^{*+}) = 0$）。
3. **审计落盘**：向 `TraceLog` 写入本次点火的完整快照与门槛诊断记录。
4. **异步扇出**：通过 `BroadcastBus` 向所有子系统非阻塞派发 `BroadcastPacket`（若 `ConsciousnessSubsystem.is_streaming` 为真，则路由至其 `on_interrupt_broadcast` 钩子，否则路由至 `on_broadcast`）。
5. **重排唤醒**：更新或清除下一次 `t_cross` 唤醒句柄。

---

## 第 4 章　舞台内六类基准平权子系统规范（`m_agent.subsystems`）

> 按 v1 实际落地源码逐一整理的运转机制、实算时间线与已知局限见 [子系统机制文档](../subsystems/README.md)。

### 4.1 六类基准子系统统一参数量纲表

为确保无状态实时门槛 $\Theta(t)$ 与跨模块竞选在同一标尺下工作，所有子系统的 $P_0, U_0, \kappa$ 必须严格归一化于 `[0.0, 1.0]`。系统在时间轴上形成**“秒级闪念（意识流）— 分/时级在途事项（临时意图）— 周/月级底色驱力（长期倾向）”**的三阶完整光谱：

| 子系统标识 | 核心信号类型 | 初始 $U_0$ 范围 | 挂念度 $\kappa$ | 痕迹寿命 $\tau_P$ | 不应期 $\tau_R$ | 计入 $\mathcal{A}_{\text{short}}$ |
| --- | --- | --- | --- | --- | --- | --- |
| `sensory` | `SENSORY_ONSET` | `0.55 ~ 0.95` | `0.0` | `4s ~ 10s` | — | **是** (`True`) |
| `action` | `EFFERENCE_COPY` | `0.02 ~ 0.08`（`< U_floor`） | `0.0` | 随动作在途维持，结束后 `4s ~ 8s` | — | **是** (`True`) |
| `memory` | `MEMORY_ECHO` | `0.30 ~ 0.85`（按相关/冲突度） | `0.0` | `15s ~ 30s` | 单条目内部不应期 `10m ~ 60m` | **是** (`True`) |
| `consciousness` | `THOUGHT` / `VOLITION` | `0.30 ~ 0.75` | 闭合 `0.0` / 未决疑问 `0.45 ~ 0.60` | `25s ~ 40s` | `2s ~ 4s` | **是** (`True`) |
| `intention` | `EPISODIC_INTENTION` | 回弹上限 `0.35 ~ 0.55`（线索命中时瞬时 `0.75+`） | 未完结 `0.35 ~ 0.55` | `30m ~ 数小时` | `20s ~ 2m` | **否** (`False`) |
| `drive` | `LONG_TERM_DRIVE` | 慢充包络上限 `~0.25` | 未达成 `0.20 ~ 0.30` | `数周 ~ 数月` | `4h ~ 8h` | **否** (`False`) |

### 4.2 流式感官子系统（`SensorySubsystem`）

- **职责边界**：将外部环境输入（用户消息、多模态感知事件）以及**主体自身外显输出的重传入回流（Reafference）**转化为标准 `SENSORY_ONSET` 信号。
- **静态背景抑制约束**：仅对**新近发生的状态变化**生成高 $P_0$、高 $U_0$ 的瞬态事件；恒定不变的静态环境背景不得持续注入高 $P_0$ 信号，以免永久垫高 $\Theta(t)$ 锁死静夜内生通道。

### 4.3 异步记忆子系统（`MemorySubsystem`）

- **非阻塞关联检索**：在 `on_broadcast` 中读取 `packet.focus` 与 `packet.stage` 组合检索线索，在独立异步任务中执行慢检索；检索完成后将命中结果封装为 `MEMORY_ECHO` 推入自身暂存并通知容器，天然实现“不等待慢任务收敛”与事后联想插播。
- **自治编码与条目级不应期**：何种广播内容值得高权重持久化刻录，完全由记忆子系统内部策略自治决定；同时，子系统内部对每条记忆维护 `last_recalled_ms` 冷却索引——刚被检出广播过的同一记忆条目在内部不应期内不再重复高分抛出，从而无需外部计数器即可保证静夜回声链在耗尽新鲜关联记忆后自然平息。

### 4.4 执行 / 动作子系统（`ActionSubsystem`）

- **严格模态过滤**：监听全局广播时，**仅认领 `packet.focus.kind == SignalKind.VOLITION` 的外显意向信号**启动外部执行器（如向用户输出话语或执行外部动作），对 `SignalKind.THOUGHT` 一律忽略。
- **动作副本与回流闭环**：
  1. 动作启动后，立即在自身暂存中挂载高 $P$（如 `0.85`）、极低 $U$（`< U_floor`，顺利执行时不抢夺聚光灯）的 `EFFERENCE_COPY` 信号，使 `Stage` 始终保有“我正在执行何事”的现场底色；
  2. 外显言语或物理动作的实际执行结果（包括中途受阻失败或已脱口而出的话语）同步经外部环境/感官通道闭环回流舞台，支撑动作受阻重决策与事后自我纠偏。

### 4.5 临时意图 / 近期任务子系统（`IntentionSubsystem`）

该子系统专门填补“30 秒意识短时闪念”与“数月长期人生倾向”之间的**分钟 ~ 小时级在途事项空白**（对应认知科学中的前瞻性记忆与近期未竟意图，如*“刚答应帮对方对比两份资料”*、*“水壶还在火上”*、*“等日志发来后排查”*）：

- **严禁复辟“步骤状态机 / 工作流事务表”红线**：`IntentionSubsystem` **只维护未竟意图的挂念张力与触发条件，绝不存储 `Step 1 -> Step 2 -> Step 3` 的执行编排图（DAG）或工具调度步骤**。当打断结束、实时门槛 $\Theta(t)$ 在白天交互间隙回落至 `0.30` 左右时，该子系统凭借高于长程倾向的中程张力（$\kappa \in [0.35, 0.55]$，无需等到深夜）赢得广播，将未竟意图重新推回舞台；至于具体下一步如何执行，完全由舞台内的意识流（LLM）结合记忆与当前 `Stage` 自主决策。
- **三项本地自治机制（均在 `on_broadcast` 内独立完成，零容器特判）**：
  1. **在途推进保鲜（Progress Refresh）**：当广播总线上出现持续推进该意图的动作副本或关联思考时，子系统在内部刷新该意图的活跃起点 `onset_ms` 并重置短不应期（`20s ~ 2m`）——顺畅干活时静默不催促，一旦半途被岔开停滞超过 $\tau_R$ 且现场安静下来，即自动回弹提醒接回正事；若琐碎临时意图被连续高优大事压制超过数小时（`>\tau_P`），则随 $P(t) \to 0$ 自然过期遗忘，不留永久僵尸工单。
  2. **条件线索点火（Cue-Triggered Ignition）**：对条件型临时任务（如*“等某人上线把结论发给他”*），平时保持低 $\kappa$ 潜伏；一旦在 `on_broadcast` 中监测到匹配的外部线索进入 `Focus`，立即提升其瞬时张力刺破 $\Theta(t)$ 触发广播。
  3. **达成回声自消解**：监听到交差完成或意图取消的广播证据后，在子系统内部将对应包络的 `kappa <- 0.0`。

### 4.6 长期倾向 / 关切子系统（`DriveSubsystem`）

- **长程张力源**：承载跨周至跨月尺度的底色动机与未竟关切（`stage_onset_ms = None, τκ = 30d, τP = 30s`）。未广播前 `P(t) == 0`，既不抬高 `Θ(t)` 也不泄露进 `Stage`；因其张力上限较低（`~0.22`），白天让位于外部交互与临时意图；当深夜外界与短时现场完全沉寂、$\Theta(t) \to U_{\text{floor}}$ 时，无需任何硬编码定时器即可自然赢得广播上台留痕 30 秒，并在点火瞬间放电进入小时级慢恢复期（彻底消除平息后毫秒级原地重启死锁）。
- **广播回声自消解**：在 `on_broadcast` 中自主匹配目标达成证据，一旦判定某项关切已了结，立即在子系统内部将该信号的 `kappa <- 0.0` 并调用 `ctx.notify_signal_changed()`。

### 4.7 舞台内意识流模块（`ConsciousnessSubsystem`）

意识流模块封装当代自回归流式 LLM，承担舞台内连续推演与外显意向拍板职责，核心内部机制包含四部分：

1. **流式状态与中断无缝融合**：
   - `IDLE` 态收到广播时，启动新的自回归流式生成任务；
   - `STREAMING` 态中途收到 `on_interrupt_broadcast(packet, ctx)` 时，取消当前底层流式连接并保留已产出的有效前缀，在前缀末尾内联插入新广播焦点提示块后立即发起续写请求，使打断、多任务礼貌权衡与话题回接均在单一自回归序列内自然完成。
2. **句读落点切片与模态结构化协议**：
   - 流式解码器按“单个完整语义念头落点”将生成流实时切分为离散舞台信号，并通过轻量结构化标签（如 `<thought ...>` 与 `<volition ...>`）解析模态与未闭合属性（陈述落定赋予 `kappa = 0.0`，悬疑求索赋予 `kappa > 0`）；
   - 当意识模块仅输出 `THOUGHT`（或生成收束后进入 `IDLE`）而不发出 `VOLITION` 时，系统对外即天然呈现**合法沉默**。
3. **单话头接力棒（Baton Passing）闭合器**：
   - 模块内部维护当前活跃思绪链的未闭合前驱引用 `active_open_envelope`；
   - 当顺着同一话头继续产出下一句念头，或当早先被打断悬空的疑问信号触发二次回弹广播（`packet.focus.signal_id` 命中本模块未闭合信号）并被本模块接住续写时，立即将旧信号的 `kappa <- 0.0`，把接力棒移交至最新产出的念头。
4. **防超窗作弊视野裁剪器（Context Pruner）**：
   - 每次组装送入底层 LLM 的历史意识流上下文时，严格按各历史念头包络在当前时刻 `now_ms` 的在场度过滤，**仅保留 $P(t) > P_{\min}$ 的近期在场片段**；已衰减归零的早期片段必须移出可见窗口（除非被记忆子系统作为 `MEMORY_ECHO` 重新广播上台），确保模型与舞台遵循完全一致的自然遗忘边界。

---

## 第 5 章　开源插拔扩展契约与第二阶段演进接口

### 5.1 开源平权子系统接入契约

社区贡献者可在不修改 `m_agent.core` 任何一行代码的前提下，通过实现 `Subsystem` 协议将新能力平权注册进容器：

- **多模态流式传感器插件**（语音流 VAD、视觉变化检测、系统事件监听）：将原始连续流转换为变化边缘触发的 `SENSORY_ONSET` 包络。
- **异步动态工具链插件**：将耗时外部工具封装为认领特定 `VOLITION` 载荷的执行节点，执行期间维护在途 `EFFERENCE_COPY` 并将工具返回结果通过感官/事件回流舞台。
- **情感稳态与生理背景插件**：维护随广播内容缓慢漂移的效价/唤醒度状态，作为背景信号参与 `Stage` 语境构建。

所有第三方插件必须遵守量纲守则：`p0, u0, kappa` 严格限制在 `[0.0, 1.0]`，持续性潜伏状态必须保持 `stage_onset_ms = None`（仅在赢得广播时由容器置位），严禁以恒定满额 `u0 = 1.0` 垄断竞选阀门。

### 5.2 第二阶段 `world_sync` 预留校准钩子（`PreValveCalibrator`）

为支撑第二阶段引入“外部规律习惯化（熟视无睹）”与“预期违背/缺失异常检测（如无声抓空、口误自纠、周期刺激骤停）”，容器在外部信号入台与竞选阀门之间预留单一纯净钩子：

```python
class PreValveCalibrator(Protocol):
    """第二阶段 world_sync 预期校准扩展钩子（v1.0 默认使用 IdentityCalibrator 直通）。"""

    def calibrate_onset_urgency(
        self,
        envelope: SignalEnvelope,
        current_stage: tuple[StageItemSnapshot, ...],
        ctx: RuntimeContext,
    ) -> float:
        """校准外部感官信号的初始张力 u0；禁止修改内部 LONG_TERM_DRIVE 信号。"""
        ...
```

- **v1.0 默认行为**：注入 `IdentityCalibrator`，直接返回原始 `envelope.u0`，保持第一版核心极简无状态。
- **v2.0 演进边界**：接入 `world_sync` 时，仅允许其前向抵消已被预测的外部感官输入的 `u0 -> 0.0`（保留 `p0` 在场，抑制广播点火），或在预期落空时主动生成一条高 `u0` 残差信号入台；严禁 `world_sync` 拦截或抵消 `LONG_TERM_DRIVE` 的慢充电张力。

---

## 第 6 章　代码工程拓扑、可观测性与机制验收准则

### 6.1 `src/m_agent/` 模块目录蓝图

严格对齐项目根目录 [pyproject.toml](../../pyproject.toml) 的 `src` 包结构，第一版核心代码按以下职责解耦组织：

```text
src/
└── m_agent/
    ├── __init__.py
    ├── __main__.py                 # CLI 入口（python -m m_agent lab）
    ├── py.typed
    ├── contracts/                  # 零依赖纯数据契约与 Protocol 接口层
    │   ├── clock.py                # RuntimeContext, CancelHandle
    │   ├── signals.py              # SignalKind, SignalEnvelope, StageItemSnapshot, BroadcastPacket
    │   └── subsystem.py            # Subsystem, StreamingConsciousness, PreValveCalibrator
    ├── core/                       # 无意识基础设施容器内核（零业务与零 LLM 供应商耦合）
    │   ├── clock_impl.py           # VirtualClock（确定性快进单测）与 RealTimeAsyncClock
    │   ├── dynamics.py             # P(t), U(t), Θ(t) 纯函数计算与最早越线时刻 t_cross 求解器
    │   ├── valve.py                # StageSampler 与无状态 CompetitionValve
    │   ├── container.py            # UnconsciousContainer 主闭环与原子点火事务
    │   └── trace.py                # 结构化可观测审计日志 TraceLog（支持 JSONL 落盘）
    ├── subsystems/                 # 舞台内六类基准平权子系统实现
    │   ├── base.py                 # EnvelopeStore 与 BaseSubsystem
    │   ├── sensory.py              # SensorySubsystem（外部输入）
    │   ├── memory.py               # MemorySubsystem（KeywordMemoryStore / EmbeddingMemoryStore）
    │   ├── action.py               # ActionSubsystem（volition 认领与动作副本维护）
    │   ├── intention.py            # IntentionSubsystem（分钟~小时级临时意图、在途保鲜与线索点火）
    │   ├── drive.py                # DriveSubsystem（周~月级长程未竟关切）
    │   └── consciousness/          # ConsciousnessSubsystem（可插拔流式意识模块）
    │       ├── backends.py         # ConsciousnessBackend / TemplateBackend / RecordingBackend
    │       ├── stream_engine.py    # IDLE/STREAMING 状态机与中断内联拼接
    │       ├── clause_parser.py    # 念头落点切分与 thought/volition 解析
    │       └── context_pruner.py   # 单话头接力棒闭合器与基于 P(t) 的视野同步裁剪
    ├── adapters/                   # 零第三方依赖外部模型适配层
    │   ├── config.py               # .env 解析、Endpoint 校验与 LabConfig
    │   ├── http_json.py            # 受限标准库 HTTPS/localhost JSON POST 客户端
    │   ├── embedding.py            # OpenAI 兼容 EmbeddingClient
    │   └── llm_stream.py           # OpenAI 兼容 SSE 流式 OpenAIStreamBackend
    └── lab/                        # 本地 Web 实验台（复用 v3 舞台与柱状图前端）
        ├── session.py              # LabSession 会话封装与命令入口
        ├── tracks.py               # 外部事件轨道调度与随机环境轨道
        ├── server.py               # 标准库 asyncio HTTP/1.1 + SSE 服务
        ├── tracks/                 # 内置演示轨道 JSON（demo_ask_way / quiet_night）
        └── static/                 # index.html, lab.js, trace-mirror.js
```

### 6.2 全链路可观测审计（`TraceLog`）

由于异步连续时间系统的涌现行为无法靠传统的“单轮输入-输出字符串匹配”调试，容器内置结构化事件审计流，每次点火或关键状态跃迁输出一条不可变 `TraceRecord`：

- `event_type`：`IGNITION_BROADCAST` / `SIGNAL_EMITTED` / `ENVELOPE_UPDATED` / `SIGNAL_REMOVED` / `KAPPA_CLOSED` / `STREAM_INTERRUPTED` / `IDLE_SLEEP` / `PARAMS_CHANGED` / `ACTION_OUTPUT` / `SUBSYSTEM_ERROR` / `NOTE`；
- `timestamp_ms`：当前单调物理时刻；
- `threshold_theta` 与 `short_stage_p_sum`：点火瞬间的实时门槛及短时现场拥挤度诊断值；
- `candidates_digest`：各候选信号的 `(signal_id, presence_p, urgency_u, kappa)` 快照；
- `focus_id` 与 `stage_ids`：本次广播选中的焦点与在场集合。

### 6.3 机制级确定性验收准则（契约不变量测试）

遵循 **INV-4（反“补 Bug 式拟合”红线）**，自动化测试套件（`tests/`）基于 `VirtualClock` 检验**底层动力学公理的不变量与可证伪边界**，而非硬编码主观对话剧本：

1. **防帧重复与单次放电断言**：注入单条 `kappa = 0` 的高 $U_0$ 感官脉冲后推进虚拟时钟直至 $P(t) < P_{\min}$，断言该信号**有且仅触发 1 次**广播，且驻留期内 `Stage` 快照可持续观测到其单调递减的 $P(t)$。
2. **忙时脉冲间隙防插嘴断言**：模拟间隔 `2s ~ 3s` 的多轮高强度外部对话脉冲序列，断言期间后台处于回弹态的中低张力信号被实时高门槛 $\Theta(t)$ 压制而不切碎当前流；验证短时打断（`<\tau_P`）在余音退潮后可触发单次回弹广播，而长时交互（`\gg \tau_P`）结束后旧信号包络已衰减至 `P_min` 以下不再触发广播。
3. **闭合零重播断言**：对任意 `kappa > 0` 的未闭合信号，在模拟交棒或收到达成广播令 `kappa <- 0.0` 后（此时 $P(t)$ 仍高达 `> 0.6`），推进虚拟时钟跨越多个 $\tau_R$ 周期，断言其 $U(t) \equiv 0$ 且**零次重播**。
4. **静夜唤醒、防死锁休止与零源零空转断言**：在 `VirtualClock` 下快进至外部刺激归零窗口，断言长程关切在 $\Theta(t) \to U_{\text{floor}}$ 时无需外部定时器即可自然点火一次；当关联记忆条目依次进入不应期后，原长程关切处于小时级慢充谷底（$U \ll U_{\text{floor}}$），系统彻底进入 `IDLE_SLEEP`（后续无任何定时器空转，亦无毫秒级死锁重启）。
5. **临时意图日间恢复、线索点火与超期自然过期断言**：验证 `EPISODIC_INTENTION` 在经历 `3~5 分钟` 外部攀谈打断后（此时 `30s` 短时闪念已衰减归零），仍可在日间交互间隙越过回落的 $\Theta(t)$ 触发恢复广播（无需等到静夜 `U_floor`）；验证条件线索命中时的瞬时点火，以及被高优脉冲持续压制超 `>\tau_P`（数小时）后的零僵尸单自然过期。
6. **超窗视野同步遗忘断言**：断言当早期念头的 $P(t) \le P_{\min}$ 且未被记忆子系统或临时意图子系统广播召回时，`ContextPruner` 生成的 LLM 输入上下文中**完全不含**该早期念头文本。
