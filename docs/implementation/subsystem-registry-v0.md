# 子系统协议与注册机制：首版实现

> 本文记录独立子系统的首次实现范围。后续已接通中枢、工作空间和主体，实际新增范围见[运行实现](runtime-v0.md)，并由[整体验收报告](../validation/v0-validation-report.md)记录结果。原有有效代码与独立测试继续保留。

日期：2026-09-12

本次实现解决的是：**用同一套规则接入子系统，让调用方能够发现能力，并独立调用文字输入、时间查询、语音输出和记忆访问。** 注册表负责登记与校验；每个子系统维护自己的工作与结果。本轮没有实现控制中枢、采样形成 PSS、工作空间或责任主体。

## 1. 已落地的模块

| 代码位置 | 是什么、负责什么 |
| --- | --- |
| [contracts/data.py](../../src/m_agent/contracts/data.py) | 接口传递的数据：身份引用、能力描述、请求、结果、状态快照等；数据类不可原地修改 |
| [contracts/interfaces.py](../../src/m_agent/contracts/interfaces.py) | 各类子系统必须提供的方法，以及启动时宿主提供的依赖 |
| [contracts/validation.py](../../src/m_agent/contracts/validation.py) | 将结构名称映射到数据类型，并在调用入口校验数据；不执行业务能力 |
| [registry.py](../../src/m_agent/registry.py) | 三类注册入口、重复与兼容性检查、实例查找及能力查找 |
| [subsystems/base.py](../../src/m_agent/subsystems/base.py) | 子系统内部可复用的生命周期、请求去重、等待预算、结果保留和确认逻辑 |
| [bootstrap.py](../../src/m_agent/bootstrap.py) | 构造四个实例并完成登记；不自动启动它们 |
| [adapters/speech.py](../../src/m_agent/adapters/speech.py) | 语音后端需要遵守的接口及无声模拟器；可由真实合成与播放实现替换 |

这里 `BaseSubsystem` 的请求记录和工作任务属于各个子系统实例，不承担主体调度、关注筛选或跨子系统统筹，因此不构成控制中枢。

## 2. 已注册的实例与能力

| 注册身份 | 分类 | 能力及调用入口 | 当前能力范围 |
| --- | --- | --- | --- |
| `perception.user_text` | 感知 | `user_text.receive` → `accept` | 接纳并保留文字原文，不建立事务或生成回复 |
| `execution.speech` | 执行 | `speech.speak` → `submit` | 串行排队、取消、状态查询与终态报告；启动时必须注入语音适配器 |
| `execution.time` | 执行 | `clock.now` → `call` | 当前时钟的直接查询；相同请求重试返回原时间 |
| `memory.rag` | 记忆 | `rag.ingest` → `ingest`；`rag.retrieve` → `retrieve` | 材料去重、整批发布、固定版本检索与来源定位 |

语音模拟器只模拟合成与播放的耗时和停止反馈，不发出声音。真实适配器必须提供实际完成和停止证据；接口调用异常时，语音实例保留未知状态并通过适配器核实，同设备的后续输出继续等待。

记忆模块当前采用词项频次的余弦相似度，支持英文词项及中文单字、双字词项。它是最小的本地检索实现，不具备语义嵌入模型的理解能力，也不在模块内部生成答案。索引和请求记录均在内存中，进程退出后不保留。

## 3. 注册、启动、调用是三个步骤

首先构造注册表，取得已经登记的实例：

```python
from m_agent.bootstrap import build_registry

registry = build_registry()
descriptors = registry.list_descriptors()
clock = registry.get("execution.time")
binding = registry.resolve("execution.time", "clock.now")
```

`descriptors` 是只读的实例描述列表，`clock` 是实例本身；`binding` 同时包含实例与指定能力的描述。不存在的实例或能力在这两个查找接口中抛出 `KeyError`，不会自动创建或启动模块。

在一个事件循环内显式启动，之后才能接纳新请求：

```python
import asyncio
from m_agent.contracts.data import CapabilityRequest, TimeArguments, StopOptions
from m_agent.contracts.interfaces import HostContext

async def use_clock():
    started = await clock.start(HostContext(config={"default_timezone": "UTC"}))
    try:
        result = await clock.call(
            CapabilityRequest("time-001", "clock.now", TimeArguments())
        )
        print(started, result)
    finally:
        await clock.stop(StopOptions(wait_timeout_ms=1000))

asyncio.run(use_clock())
```

实际调用方需检查 `Ready`、`Completed`、`Pending`、`Rejected` 等结果分支。上述简例展示调用关系；完整的四模块演示见 [subsystems_demo.py](../../examples/subsystems_demo.py)。演示程序暂作报告接收方，正式的工作空间接入及确认责任将在中枢阶段实现。

语音实例的启动依赖示例：

```python
from m_agent.adapters.speech import SimulatedSpeechAdapter

context = HostContext(adapters={"speech": SimulatedSpeechAdapter()})
# 在同一事件循环内：await speech.start(context)
```

注册新模块时，构造符合分类接口的实例，使用 `register_perception`、`register_execution` 或 `register_memory`。注册表检查描述、结构名称、方法签名及同步/异步形式，不调用这些方法。使用新的输入输出数据类时，先以 `registry.schemas.register(SchemaRef(...), FrozenDataClass)` 登记结构；若复用 `BaseSubsystem`，可通过其 `schemas` 参数传入同一结构目录。

## 4. 与协议草案的代码对应

- `Id`、`Version`、时间等基本类型暂用 `str`、`int` 和带时区的 `datetime` 表达，由边界校验限制取值。复合数据使用冻结的数据类，集合使用元组；构造数据类本身不等于已经通过业务校验。
- `ExecutionRequest`、`MemoryWriteRequest`、`MemoryQuery` 共用 `CapabilityRequest` 外壳；各能力的 `arguments` 使用独立数据类，未知或错误的参数结构会被拒绝。
- `OperationSnapshot.request` 保存公共请求状态，外层保存操作引用、取消信息与语音进度。查询结果用 `Found.value` 取得，接纳回执用 `Accepted.receipt` 取得。
- 字段的取值错误通过接口返回 `Rejected`；编写调用代码时传入不存在的构造参数，则由 Python 构造函数报错。注册成功只说明结构检查通过，不代替对实现行为的测试。
- 已接纳的直接请求由模块持有独立工作任务。等待超时返回 `Pending`，取消等待者也不会撤销已接纳工作；`get_request` 与原请求重试均可取得后来生成的结果。
- 报告被确认后，原结果和去重信息继续保留。当前没有 TTL，到达保留上限后拒绝新请求；重启后的外部动作核实尚未实现。

## 5. 首版默认限制

`Limits` 在构造模块时可显式覆盖，并由 `Ready.effective_limits` 返回实际值：

| 配置项 | 默认值 |
| --- | --- |
| 待交付与预留结果槽位 | 256 |
| 单份报告 | 65,536 字节；允许配置的最小值为 4,096 字节 |
| 保留请求记录 | 1,024 |
| 单次采样报告数 | 最多 64 |
| 同时未终结请求 | 最多 16 |

当前能力参数上限在实现中固定：文字输入 32,768 字节；语音文本 16,384 字节；一次录入最多 16 份材料、每份文本最多 65,536 字节；检索文本 1,024 字节、`top_k` 为 1 至 20，默认 5。材料按最多 256 个 Unicode 码点切分，源位置为半开区间。后续有实际配置需求时再公开为能力配置。

时间查询默认等待 1 秒、最多 5 秒；RAG 默认等待 5 秒、最多 30 秒。语音模拟器默认合成 10 毫秒、播放 100 毫秒，可在构造适配器时调整。

时间模块默认 UTC，不依赖额外时区数据包。其他命名时区依赖 Python `zoneinfo` 可读取的时区数据库；环境缺少该时区时明确拒绝，不悄悄改用其他时区。

## 6. 验证范围与后续边界

当前测试验证注册校验、输入去重、容量预留、重复确认、直接调用超时、等待者中断、语音取消与完成竞争、未知状态核实、停止超时，以及 RAG 整批可见性和检索版本一致性。测试使用标准库 `unittest`，不需要模型、数据库、网络或音频设备。

协议草案中“统一接入工作空间”“感知信息按规则流入记忆”“报告分配给主体运行”“提交处理标记”“形成 PSS”仍属于后续中枢与工作空间工作。本次没有实现这些部件，也没有把独立模块测试视为整套主体系统已通过验收。现有文字输入与 `rag.ingest` 已提供这条数据流需要的来源和目标接口，连接、转换与交付跟踪由中枢实现。

后续依据[三份工程方案](../README.md)整体实现。控制中枢的完整范围见其中枢方案第 13 节，工作空间与主体接口见责任主体方案。类别展开、自动记忆触发、PSS 采样及主体运行目前均未实现，本文不把设计补齐列为代码完成。
