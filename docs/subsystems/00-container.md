# 00 · 无意识容器与阀门（`UnconsciousContainer`）

> 严格来说，容器不是六个“平权子系统”之一，而是承载它们、推进物理时间并分发全局广播的运转中枢。对应架构规范 [第 3 章](../architecture/01-system-architecture.md#第-3-章-无意识基础设施容器运行时m_agentcore)。

## 1. 定位与职责

`UnconsciousContainer` 统一承担五件事：
1. 通过 `_ContainerContext` 向各子系统提供时钟感知的 `now_ms / schedule_at / notify_signal_changed / spawn / sleep`（**INV-2**）；
2. 每次评估前收集全部子系统的活跃信号包络，并与内部影子快照 `_shadow` 做 diff 生成不可变 `TraceRecord`；
3. 对新出现的 `SENSORY_ONSET` 包络调用 `PreValveCalibrator` 钩子（v1 默认 `IdentityCalibrator` 直通）；
4. 调用无状态 `CompetitionValve` 执行胜者通吃点火，并严格按**原子事务顺序**完成胜出裁决（零自我抑制）、置 `winner.stage_onset_ms = now_ms`、快照冻结、容器级放电、审计落盘、非阻塞扇出；
5. 调用 `find_next_crossing` 求解下一次最早越线时刻 `t_cross`，仅注册**唯一一个**单次唤醒句柄；无候选时记录 `IDLE_SLEEP` 并零轮询挂起。

## 2. `evaluate()` 循环与防重入

实现见 [container.py](file:///e:/AI/M-Agent/src/m_agent/core/container.py#L194-L280)：

- 若 `self._evaluating` 为真（例如某子系统在 `on_broadcast` 里同步调用 `emit()` → `notify_signal_changed()`），只置 `self._pending = True` 并立刻返回，**不发生递归重入**。
- 外层 `while True` 循环在当前 `now_ms` 持续结算同毫秒内新产出或刚重武装的信号，直到 `not decision.fired and not self._pending`；单次 `evaluate()` 设 **64 次**工程保护上限（触发时写入 `NOTE` 审计记录）。
- 每个子系统的 `observe_envelopes` 与 `on_broadcast` 都包裹异常捕获，失败只记录 `SUBSYSTEM_ERROR`，不会拖垮整个容器。

## 3. 单次点火的原子顺序

![无意识容器单次点火原子顺序与零轮询调度流程](../assets/subsystems/00-container-flow.png)

平手裁决顺序（[valve.py](file:///e:/AI/M-Agent/src/m_agent/core/valve.py#L84-L101)）：更高 `U` → 更高 `P` → 更早 `onset_ms` → 字典序更小的 `signal_id`。

## 4. `find_next_crossing` 求解器

实现见 [dynamics.py](file:///e:/AI/M-Agent/src/m_agent/core/dynamics.py#L103-L185)：

- **候选筛选**：当前 `vitality(t_now) > p_min`，且满足下列之一：
  - 未放电/慢充锚定前（`last_fired_ms is None`），且 `urgency(t_now) > u_floor`；
  - 已放电/慢充锚定后，`kappa_at(t_now) > u_floor`。
- **上界截断**：`t_end = min(t_now + 7d, max over candidates of onset + eff_tau_kappa * ln(bound0 / u_floor))`。
- **自适应步长扫描**：每步取 `step = max(1, int(0.05 * min_active_timescale))`，其中 `timescales` 包含仍存活台上信号的 `τP`、候选信号的 `eff_tau_kappa`，以及尚未完全充饱（`dt_fire <= 10 * τR`）的候选信号 `τR`。一旦 `g(next_t) = max U - Θ > 0`，在 `(prev_t, next_t]` 上做**整数二分**，返回严格满足 `g(t*) > 0` 的最小整数毫秒。
- 无候选时返回 `None`，容器不注册任何定时器。

## 5. `trace` 影子 diff 与 `Calibrator` 钩子

- `_sync_trace`（[container.py](file:///e:/AI/M-Agent/src/m_agent/core/container.py#L129-L176)）对比每个信号的完整状态字典：
  - 新增 `signal_id`：若是 `SENSORY_ONSET`，先调用 `calibrator.calibrate_onset_urgency(env, current_stage, ctx)` 并夹到 `[0, 1]` 写回 `env.u0`，再记录 `SIGNAL_EMITTED`；
  - 状态字段变化：记录 `ENVELOPE_UPDATED`；若 `kappa` 从 `> 0` 变为 `<= 0`，额外记录 `KAPPA_CLOSED`；
  - 从 `observe_envelopes` 中消失：记录 `SIGNAL_REMOVED`。
- `TraceLog`（[trace.py](file:///e:/AI/M-Agent/src/m_agent/core/trace.py#L46-L99)）支持内存订阅与追加写 JSONL 文件；实验台前端 `trace-mirror.js` 正是通过消费这条事件流做到与 Python 内核误差 `1.11e-16` 的回放一致。
- 第二阶段 `world_sync` 只需替换传入的 `PreValveCalibrator`，无需修改容器主循环。

## 6. 时钟实现

[clock_impl.py](file:///e:/AI/M-Agent/src/m_agent/core/clock_impl.py) 是内核中**唯一允许读取真实事件循环时间**的文件（由 [test_static_rules.py](file:///e:/AI/M-Agent/tests/test_static_rules.py) 强制校验）：
- `VirtualClock`：纯确定性堆调度，驱动单测与离线 fixture，直接快进数小时无需真实等待；遇到真实异步 I/O 会立刻报错；
- `RealTimeAsyncClock`：单一 `loop.call_later` 定时器，支持 `speed`（含暂停 `0`、倍速 `3600×`）与 `skip_to(t)`，供实验台运行。

## 7. v1 已知局限

- 同毫秒内允许连续多次点火，靠 `_MAX_EVAL_ITERATIONS = 64` 防止异常子系统死循环；
- `PreValveCalibrator` 目前仅接了 `IdentityCalibrator` 直通，尚未接入预期违背/习惯化逻辑。

## 8. 代码索引

- [container.py](file:///e:/AI/M-Agent/src/m_agent/core/container.py) · [dynamics.py](file:///e:/AI/M-Agent/src/m_agent/core/dynamics.py) · [valve.py](file:///e:/AI/M-Agent/src/m_agent/core/valve.py) · [trace.py](file:///e:/AI/M-Agent/src/m_agent/core/trace.py) · [clock_impl.py](file:///e:/AI/M-Agent/src/m_agent/core/clock_impl.py)
- 测试：[test_dynamics.py](file:///e:/AI/M-Agent/tests/test_dynamics.py) · [test_container.py](file:///e:/AI/M-Agent/tests/test_container.py) · [test_static_rules.py](file:///e:/AI/M-Agent/tests/test_static_rules.py)

