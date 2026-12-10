# 真实 LLM 决策边界

`m_agent.subject.llm.LLMReasoningAdapter` 将真实模型的 JSON 输出转换为现有 `Proposal`，交给原有 `SubjectRunner` 执行。它不持有中枢、工作空间或子系统，没有直接写状态或执行动作的路径。跨次运行不保留聊天历史；事务、活动、动作和证据仍从独立工作空间读取。

## 组装

```python
from m_agent.subject.llm import LLMReasoningAdapter
from m_agent.contracts.data import TimeArguments, RetrievalArguments
from m_agent.subsystems.execution.artifact import ArtifactArguments

adapter = LLMReasoningAdapter(
    client,  # async chat(messages, *, json_mode=True) -> str
    capability_argument_types={
        "clock.now": TimeArguments,
        "rag.retrieve": RetrievalArguments,
        "artifact.publish": ArtifactArguments,
    },
    instructions="应用的业务约束；不得在这里写入 API 密钥。",
    record_responses=False,
)
```

调用端负责选择并配置真实模型、网络超时和输出 token 上限。参数类型映射只允许显式声明的冻结 dataclass；实际能力仍必须出现在中枢注册清单中。模型声明一个类型或方法名不能增加权限。

## JSON 格式

模型输出一个对象，不使用 Markdown 包装。命令参数采用服务方法的具名参数：

```json
{
  "commands": [
    {
      "method": "get_action",
      "arguments": {"action_ref": {"action_id": "从 prepare_action 返回的真实 ID"}}
    }
  ],
  "result": null
}
```

`result` 使用 `SubjectRunResult` 的字段；`patch` 使用 `WorkspacePatch`。数组转换成 tuple，嵌套记录按字段声明转换成 dataclass。解析器拒绝未知方法、未知字段、重复 JSON key、错误类型、非有限数字、过深结构和超限响应。服务仍执行凭据、版本、容量、请求身份、引用及业务校验；错误回到下一步的模型上下文，受运行器的修复次数限制。

初始工作空间视图在单次运行中固定。提示要求写入后依据服务反馈或 `read_workspace` 获取新版本，并要求先保存活动、再准备稳定动作、最后用真实返回的动作 ID 派发。请求接纳不代表完成，终态及实际效果必须来自可靠收件。自动录入、自动浮现和主体语义判断保持不同职责。

为避免模型在 `prepare_action → invoke_action → get_action` 等多步调用中遗忘上一批之外的真实动作 ID 和已读版本，运行器另保留本次运行的 `service_history`。每条含实际服务方法、具名参数、返回或错误和步骤号，模型仍自行决定下一步。`feedback` 保持只表示最新一批结果，历史不会变成隐式最新快照，也不跨运行保存；跨次接续必须读工作空间。历史最多 32 条、32 KiB，进入模型上下文时最多占上下文预算的三分之一且不超过 8 KiB，与其余内容共同服从原有总字节上限。超限正文及条目有明确省略标记。模型 JSON 投影统一移除嵌套 `lease` 字段，原有权威存储不变。

## 容量与诊断

每次请求发送固定系统说明和一个有界 `ModelContext`；不追加隐式聊天历史。业务上下文按 `RunBudget.max_context_bytes` 校验，系统说明及从类型生成的字段参考另有默认 32 KiB 上限，因此完整模型输入上界为两者之和。默认响应上限 64 KiB，JSON 深度不超过 32、节点不超过 8192、单个集合不超过 256 项。外部请求的截止时间由运行器及 HTTP 客户端共同约束。

`diagnostics` 返回至多 64 条诊断副本，可配置 1—256 条；包括 run_id、step、耗时、UTF-8 输入/输出字节数及解码结果。默认不保存响应正文。显式启用 `record_responses=True` 时，每条保留至多响应上限的模型输出，供本地真实验证审计；业务正文可能包含用户信息，应按业务数据管理。系统不记录 API 密钥、运行凭据或完整输入上下文。网络异常只上报异常类型，避免异常字符串夹带请求头。

## 边界验证

```powershell
$env:PYTHONPATH = 'src'
& 'F:\ProgramData\miniconda3\python.exe' -m unittest discover -s tests -p test_llm_reasoning.py -v
```

该测试只替代模型传输，检查真实运行器的解码、受控调用、版本错误反馈、有限修复和诊断容量。它不等同于真实模型理解质量验证；真实远端综合场景由单独入口运行并记录实际调用和执行证据。

`tests/test_service_history.py` 另通过真实中枢、工作空间、主体运行器及真实时钟查询能力验证六步交互，检查新动作 ID 跨步骤可用、请求只派发一次、最终提交使用真实已读版本，以及历史容量和凭据投影。
