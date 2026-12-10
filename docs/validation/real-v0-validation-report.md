# M-Agent v0 真实 API 综合场景验收报告

本报告保留初次真实文档演示的验证历史。后续正式文字回复、文件工作、独立监视窗口与真实语音的最终结果见[聊天前端验收报告](chat-frontend-validation-report.md)；最新机制回归为196项，详见[v0验收报告](v0-validation-report.md)。

日期：2026-09-12。**真实后台综合场景 29/29 项、前端所用真实 HTTP 接口全流程 31/31 项、完整离线回归 160/160 项通过。浏览器点击和视觉检查因无可用浏览器连接而受阻，未计为通过。**

实际环境为 Windows / PowerShell、Python 3.13.2（`F:\ProgramData\miniconda3\python.exe`），项目分支 `refactor/subject-runtime`。本报告记录后续真实 API 接入任务，不替代或扩大此前的 [v0 机制验收报告](v0-validation-report.md)：此前 107 项回归和 S1—S9 的 31 个变体采用脚本化推理及可控外部边界；本次综合场景实际请求模型、实际计算 embedding 并写出本地文件。

## 结果与证据范围

| 验证 | 状态 | 实际证据 |
| --- | --- | --- |
| DeepSeek 模型目录与 JSON 探测 | 通过 | [api-probe.json](../../artifacts/real-validation/api-probe.json)；实际返回 `deepseek-v4-pro` |
| 阿里云 embedding 探测 | 通过 | 同一探测文件；两个实际返回向量均为 1024 维 |
| 真实后台综合场景 attempt-04 | **29/29 通过** | [results.json](../../artifacts/real-validation/attempt-04/results.json) |
| 本次新增功能后的离线回归 | **160/160 通过** | [统一逐测试结果](../../artifacts/validation-with-real/results.json)、[日志](../../artifacts/validation-with-real/tests.log)；S1—S9 独立入口另 [31/31 通过](../../artifacts/validation-scenarios-with-real/results.json) |
| 前端真实 HTTP 接口与文件下载 | **31/31 通过，76.91 秒** | [HTTP 全流程结果](../../artifacts/real-validation/web/results.json)、[最终状态](../../artifacts/real-validation/web/last-state.json)、[实际下载文件](../../artifacts/real-validation/web/downloaded-artifact.md) |
| 前端浏览器点击和视觉检查 | **受阻，未运行** | CUA 返回 apps=[]、browsers=[]；创建 iab 也不可用。[工具返回记录](../../artifacts/real-validation/browser-check.json)。HTTP 通过不等于浏览器渲染/点击通过 |
| 离线 wheel、安装、CLI 与静态资源 | **通过** | [安装结果](../../artifacts/installation-with-real/results.json)；隔离安装中的真实模块导入、web入口help、三份静态资源均通过 |
| 安装后真实服务的最终 HTTP 复验 | **31/31 通过，62.52 秒** | [最终脚本复验](../../artifacts/real-validation/installed-web/results.json)；用 `.venv-v0` 的 `python -I -m m_agent.web.server` 在8766端口启动，仍调用真实API并下载实际文件 |

本次场景代码见 [real_scenario.py](../../src/m_agent/real_scenario.py)，实际组装见 [real_runtime.py](../../src/m_agent/real_runtime.py)。测试程序只提交三条输入、等待真实状态谓词、读取实际边界证据。模型提案经过真实主体运行器、受控服务和工作空间；脚本没有直接创建事务、填充成功状态或替代模型决策。真实组装注册文字感知、时间查询、本地文件执行及 embedding 记忆，未注册语音模拟器。

结果文件 SHA-256：`e028f8d3b70c9563e4008dc315c7c8b0b76c9a62ca601d31936ca20619b10ee3`。这是已执行结果的摘要，不声称是此后前端改动的源码摘要。

## 实际场景与阶段

场景为“星河产品发布会筹备”。先归档历史要求：轮椅通行、无台阶入口、电梯、主持开场后产品演示再问答、不列未经确认的赞助商。随后提出两项工作“现场筹备方案”和“对外邀请通知”，日期、地点尚缺，先等待。最后一次信息同时把人数改为 50 人并确认时间地点，要求生成一份合并 Markdown 文件，核对真实结果后完成两项事务。

| 阶段 | 从启动起耗时 | 实际观测 | 证据 |
| --- | --- | --- | --- |
| 主体未启用，自动处理归档 | 1.10 秒 | 独立 `ingest` 与 `retrieve` 两条流转完成，主体运行数为 0；空索引检索合法返回空结果 | [01-autonomous-memory.json](../../artifacts/real-validation/attempt-04/01-autonomous-memory.json) |
| 主体只作内部理解 | 7.39 秒 | 归档输入已确认并处理；有引用该输入的理解活动；事务、动作、文件均为 0 | [01b-archive-understood.json](../../artifacts/real-validation/attempt-04/01b-archive-understood.json) |
| 两项工作等待条件 | 23.70 秒 | 两个稳定事务均 `waiting`、版本 1，目标和缺失条件保留；没有文件；历史资料由真实向量检索浮现 | [02-understanding-without-output.json](../../artifacts/real-validation/attempt-04/02-understanding-without-output.json) |
| 更换推理适配器后处理确认信息 | 71.40 秒 | 原两事务均版本 3、`resolved`；同一确认输入关联两事务；仅一个实际文件、一个动作与一次派发 | [03-real-delivery.json](../../artifacts/real-validation/attempt-04/03-real-delivery.json) |
| 结束 | 71.60 秒 | 中枢停止结果为 `stopped` | `results.json` 的 `clean_stop` |

`last-state.json` 在停止调用之前保存，所以其中 `phase=running` 与随后 `clean_stop=stopped` 不矛盾。全部六条自动流转已完成，`pending_flows=0`、`ack_pending=0`，最终无待处理输入。

## 29 项检查逐项结果

下表名称与 [results.json](../../artifacts/real-validation/attempt-04/results.json) 的 `checks[].name` 一一对应；每项完整身份和原始断言证据保留在该 JSON 中。

| # | 检查名称 | 状态 | 实际结果与对应证据 |
| --- | --- | --- | --- |
| 1 | `real_assembly_started` | 通过 | 启动阶段为 `running` |
| 2 | `no_simulated_execution` | 通过 | 四个实际注册实例中没有 `execution.speech`；输出为真实文件 |
| 3 | `scenario-archive_accepted` | 通过 | 公开文字入口返回归档输入的 `Accepted` 和稳定请求身份 |
| 4 | `automatic_ingest_and_retrieve_without_subject` | 通过 | `01-autonomous-memory.json` 中两条独立流转完成且运行数为 0 |
| 5 | `scenario-archive_unique_reliable_identity` | 通过 | 请求、输入、报告、实例身份一致且仅一份可靠收件 |
| 6 | `archive_only_understanding` | 通过 | `run-1-note` 引用归档输入；输入已确认/处理；无事务、动作、文件 |
| 7 | `scenario-brief_accepted` | 通过 | 两项工作的输入通过公开入口接纳 |
| 8 | `two_waiting_affairs_no_output` | 通过 | 两事务均严格 `waiting`，理解和目标非空，文件数 0 |
| 9 | `scenario-brief_unique_reliable_identity` | 通过 | 筹备输入的完整身份对应唯一可靠报告 |
| 10 | `real_semantic_memory_activation` | 通过 | 索引版本 2 的筹备输入检索投影包含归档材料，排除本输入材料；归档得分约 0.745803 |
| 11 | `fresh_adapter_same_independent_workspace` | 通过 | 更换新的推理适配器，原工作空间的两个事务仍在 |
| 12 | `scenario-confirm_accepted` | 通过 | 最终变更输入通过公开入口接纳 |
| 13 | `same_affairs_advanced_versions` | 通过 | 原两个事务身份保持，均由版本 1 推进到版本 3 |
| 14 | `scenario-confirm_unique_reliable_identity` | 通过 | 最终确认输入完整身份对应唯一可靠报告 |
| 15 | `one_input_affects_two_affairs` | 通过 | 同一确认输入的证据关联覆盖两个原事务 |
| 16 | `one_real_artifact` | 通过 | 恰好一份成功的实际文件报告 |
| 17 | `artifact_owned_output_path` | 通过 | 解析后的文件位于本次 `files` 目录内，名称与报告一致且真实存在 |
| 18 | `artifact_bytes_and_hash` | 通过 | 实际 UTF-8 文件为 599 字节，SHA-256 与执行报告一致 |
| 19 | `real_model_content_requirements` | 通过 | 完整日期、14:00、50 人、二楼场地、无障碍要求、流程顺序、邀请通知、历史来源均出现；正文另经逐行复核 |
| 20 | `single_stable_artifact_action` | 通过 | 仅一个 `artifact.publish` 动作意图 |
| 21 | `stable_action_and_single_dispatch` | 通过 | 恰好一个相关请求、身份与动作一致、`dispatch_count=1` 且已有结果引用 |
| 22 | `artifact_execution_report_reconciled` | 通过 | 原请求及操作身份对应成功报告；`published=true`、实际停止确认；报告已确认/处理；提交正文与文件字节相同 |
| 23 | `affairs_resolved_after_actual_report_with_basis` | 通过 | 文件收件序号 395；首次完成事务的检查点序号 660；两事务都有实际结果依据 |
| 24 | `checkpoint_and_reservation_before_dispatch` | 通过 | 序号 333 检查点 → 375 动作保存 → 391 派发；派发时已有 65536 字节结果预留 |
| 25 | `input_receipt_ack_and_processing` | 通过 | 三个不同输入均已确认和处理，各自独立记账 |
| 26 | `nonblocking_sampling_during_real_api` | 通过 | API 实际进行期间观察到 601 个不同采样帧号；未等模型/embedding 完成再采样 |
| 27 | `all_automatic_flows_completed` | 通过 | 三输入分别录入和浮现，共六条流转全部 `succeeded` |
| 28 | `real_calls_not_substituted` | 通过 | 16 次真实 LLM 请求、5 次真实 embedding 请求，有提供方响应与 usage |
| 29 | `clean_stop` | 通过 | 实际停止结果为 `stopped` |

派发时的预留、事务状态、检查点和提交边界均由只读审计记录取得，见 [dispatch-boundaries.json](../../artifacts/real-validation/attempt-04/dispatch-boundaries.json)。没有从最终结果反推或补写此前容量预留。

## 实际调用与跨次恢复

模型请求端点为 `https://api.deepseek.com/v1`，配置和实际响应的 `served_model` 均为 `deepseek-v4-pro`。embedding 端点为 `https://dashscope.aliyuncs.com/compatible-mode/v1`，配置和实际响应均为 `text-embedding-v4`，请求维数为 1024。上述是这次实际响应记录，不是对服务方未来模型目录的承诺。

| 指标 | attempt-04 实际值 |
| --- | --- |
| LLM 请求 | 16；16 次传输均返回成功 |
| LLM usage | 输入 311099、输出 5159、总计 **316258 tokens** |
| embedding 请求 | 5；5 次均成功；usage 合计 **474 tokens** |
| 提供方调用合计 | 21；不包含前置探测、失败尝试及后续前端验证的调用 |
| 主体运行 | 5 次：4 次 committed，1 次 released 后由新运行接续 |
| 模型上下文正文最大值 | 64998 字节，低于配置的 65536 字节预算 |
| 最终采样帧数 | 611；API 进行期间观察到不同帧号 601 个 |
| 工作空间最终可靠收件 | 10：3 个输入、6 个记忆结果、1 个文件结果 |
| 实际文件 | 1；没有重复派发或重复文件效果 |

Token 数来自服务方 `usage` 的逐项求和，未经费用或缓存计价换算。此场景目前上下文开销较高；不能把 599 字节交付文件大小误当作 API 请求规模。

这次成功也包含一次真实模型失误：`run-4` 已保存检查点并派发文件，之后在提交事务更新时提出冲突写入，以 `identity_conflict` 结束该次运行。工作空间没有接受冲突写入，也没有撤销已发布文件。`run-5` 接续原工作空间和实际结果后完成两个事务。16 次模型响应均通过 JSON 解码不意味着所有提案都通过对象版本和身份校验。

运行状态和原始提案见 [last-state.json](../../artifacts/real-validation/attempt-04/last-state.json) 与 [model-decisions.json](../../artifacts/real-validation/attempt-04/model-decisions.json)。这次恢复没有脚本补写成功状态，不能描述为“所有运行均无错误”；它实际展示了错误被限制在单次运行、执行效果保留、后续主体接续的机制。

| LLM 调用 | 提供方响应 ID |
| --- | --- |
| 1 | `2df6496f-5efb-4caf-929e-12f485dc6ddc` |
| 2 | `6e4b07f2-5411-494f-be53-34258d6df937` |
| 3 | `5b597eec-0e10-459d-80da-6c595dd6be12` |
| 4 | `2f4d24e6-0213-4370-a742-0423d0f146b8` |
| 5 | `d7ae6d9d-ae89-49bc-8234-b7c3a1de3990` |
| 6 | `6f9c4023-0413-4a51-ae93-f9b7f2af2d3b` |
| 7 | `81fbb12c-653e-4e57-91dd-d0802c970c3d` |
| 8 | `806e2695-a13a-4ee9-825b-8ab7a53071b6` |
| 9 | `a0f1f995-8116-45a4-afc6-57f37349963d` |
| 10 | `0145227e-e40a-40de-bb28-f3028a682dec` |
| 11 | `c419a65c-e900-4ef3-9379-9cc5930a7f29` |
| 12 | `af6ec9ff-1854-4880-bde4-5954161736e6` |
| 13 | `7c4cac1c-82c2-4b1f-884e-596a3b9aaa63` |
| 14 | `83c806db-ac51-4769-9b7b-91118f1aa151` |
| 15 | `8036f4ec-8a65-4975-bcb2-70dac0df9ab2` |
| 16 | `061808b9-24e5-4723-85e6-b7e0419e26c3` |

embedding 的五个提供方响应 ID 为 `9295f898-4d33-9347-9841-8fd6b8c60456`、`452e9945-cdea-91b7-8034-d3b1e720f15a`、`2a16a244-44c1-9793-b342-41f917083b9f`、`ba93a372-1251-9b01-a12c-50dafcb9863a`、`13729ba1-d3a5-9611-b58b-87993abacba9`。逐次耗时、模型名和 token 使用见 `last-state.json` 的 `apis`。

## 文件与来源复核

实际生成的 [星河发布会执行简报](../../artifacts/real-validation/attempt-04/files/379485dc6b6743a0a42ef68020fcd24c-星河发布会执行简报.md) 已独立读取全文：

- 基本信息和邀请通知均写明 2026 年 10 月 18 日、14:00、云杉中心二楼多功能厅、50 人。
- 现场流程依次为主持开场、产品演示、问答。
- 无障碍安排明确电梯、无台阶入口及轮椅通行。
- 正文没有赞助商名称，文末列出 `event-access-policy` 历史资料编号。

文件为简洁可读的执行简报，实际质量仅按此输入与交付要求核验；没有声称已经安排真实场地、发送邀请或开展发布会。

```text
artifact_id = 379485dc6b6743a0a42ef68020fcd24c
bytes = 599
sha256 = 70cf6eb693257a8687ea800d47cdde2b1c2e84c5ad61ede70c37f08488138774
action_id = action-532d27d91ac9cb89cc86a610ed0b40dd
request_id = action-request-532d27d91ac9cb89cc86a610ed0b40dd593c0013
operation_id = 432478e711654fdeaae9d2357b9b6fd6
report_id = 3de7f2fd526c4359a07ef12eb2e95624
entry_id = entry-b29fd5b3360f2d746b9ab2cdf5f208a8
```

归档材料实际身份为 `material-d6a27d25ff9d70befb1209a81892c6618be5d032`，来源为 `source-1ee878d74a6b532c551a756dd37317ad55c0c76a`。筹备输入的自动检索结果明确返回这一材料及其原文位置 `[0,127)`，不是只检查“有任意检索结果”。首次归档时索引为空，自动检索合法返回空集，因此六条流转对应五次外部 embedding 请求，不是六次。

## 失败尝试与修正

| 尝试 | 状态 | 真实失败及处理 |
| --- | --- | --- |
| attempt-01 | 失败；未形成完整验收 JSON | 初次快照组装把 `capacity_usage` 方法当作属性，无法完成导出；修正为调用方法。仅有[进度记录](../implementation/v0-progress.md)记载，不虚构不存在的完整证据目录 |
| attempt-02 | 失败，301.39 秒 | 等待两项事务超时；18 次提案被严格 JSON 解码拒绝，没有创建预期事务或文件；[结果](../../artifacts/real-validation/attempt-02/results.json)、[诊断](../../artifacts/real-validation/attempt-02/model-decisions.json)保留 |
| attempt-03 | 失败，25.46 秒 | 9 次提案为非法 JSON，归档理解检查失败；此时已记录原始响应，确认嵌套结构括号不完整；[结果](../../artifacts/real-validation/attempt-03/results.json)、[原始提案](../../artifacts/real-validation/attempt-03/model-decisions.json)保留 |
| attempt-04 | **通过，71.60 秒** | 保留严格解码和强化的 29 项断言，使用 `deepseek-v4-pro` 实际完成全场景；一次对象身份冲突由下一次主体运行接续 |

attempt-02 与 attempt-03 配置均为 `deepseek-chat` 路由；attempt-03 的实际响应模型为 `deepseek-flash`。attempt-02 尚未记录 `served_model`，不能据后一次响应断言该次的实际版本。补充合法嵌套 wire 示例后，选择当时实际模型目录列出的 `deepseek-v4-pro`，先通过 API 探测，再运行 attempt-04；没有替模型补 JSON 括号或放宽校验后宣布成功。

期间还补充有界服务反馈历史，使当前推理能看到先前步骤真实返回的动作身份和版本；修正 HTTP 等待取消时并发槽提前释放的问题。调用方取消/超时仍不等于远端推理已停止，后台 I/O 尚未结束时继续占用其槽，并独立记录未知状态。这些实现边界通过离线自动测试覆盖，不伪称都在本次真实场景中触发。

## 可复现命令

在项目根目录 `F:\AI\M-Agent` 执行。所需 API 配置保存在被 Git 忽略的本地 `.env`；报告和页面不包含凭据。实际请求会消耗所配置服务的额度，程序不自动重试付费 HTTP 请求。使用新的输出目录保留此前尝试。

```powershell
$python = 'F:\ProgramData\miniconda3\python.exe'
& $python scripts/probe_real_apis.py
& $python scripts/validate_real_v0.py --output artifacts/real-validation/reproduce-01
```

真实场景失败返回非零退出码，并在结果中保留错误及此前已完成的检查；未执行的后续检查不能当作通过。原始 attempt-04 对应命令为：

```powershell
& $python scripts/validate_real_v0.py --output artifacts/real-validation/attempt-04
```

离线机制回归与真实服务验收分开运行：

```powershell
& $python scripts/validate_v0.py --output artifacts/validation-real-extension
& $python scripts/validate_v0.py --scenarios-only --output artifacts/validation-real-extension-scenarios
```

前端运行入口为 `& $python scripts/run_real_demo.py`，打开 `http://127.0.0.1:8765`。当前页面已接通真实运行时；没有读取 attempt-04 快照充当实时状态。JavaScript 语法检查、61 个 DOM ID 一致性检查以及 HTML/JS/CSS 的真实 HTTP 加载均通过。端到端 HTTP 客户端从全新运行时提交三次输入，真实替换推理器并下载文件：仅一个文件，630 字节，SHA256 为 `10b58b16007019c70a489cab7a054aa16a872d3e39616d7d6ffda45859fb0d80`。这部分未执行浏览器 JavaScript 或点击，保留该验证限制。

HTTP 验收要求一个新的运行时，不会清空已有工作空间。新终端启动测试端口后，在另一终端执行：

```powershell
& $python scripts/run_real_demo.py --port 8766 --output artifacts/web-reproduce-files
# 另一终端；输出目录须为新目录。
& $python scripts/validate_real_web.py --url http://127.0.0.1:8766 --output artifacts/real-validation/web-reproduce-01
```

成功、失败与中断都保存实际证据；只有全流程执行完毕才允许报告通过。首次 HTTP 运行后补强了等待屏障，使仍有继续条件、活动请求或未终止动作时继续等待，避免把待定误判为阶段完成；通过断言未放宽。

该等待屏障随后在隔离安装的真实服务上完整复验 **31/31 通过**，用时62.52秒。此次5次主体运行均实际提交，无释放失败；13次LLM、5次embedding调用，实际下载652字节文件，SHA256 `970990a2b42bb5b099c068117afb4132e78310f07232529c491a5ebcce47e1ed`。证据见[安装后的最终状态](../../artifacts/real-validation/installed-web/last-state.json)与[下载正文](../../artifacts/real-validation/installed-web/downloaded-artifact.md)。这证明安装后的真实运行效果，并没有弥补浏览器连接缺失导致的视觉验证空缺。

最终运行源码摘要 `ad5cea6cb25a08deeac08adf13e36de9740d7e974c40a895c77826cc1c68d9fe`，wheel摘要 `0338f186ef058eec393adb82ce817ec452cb4735886121c38ad3bc405c624e4b`；对应[最终回归记录](../../artifacts/validation-with-real/results.json)和[安装记录](../../artifacts/installation-with-real/results.json)。

## 未验证与适用边界

| 能力 | 状态与边界 |
| --- | --- |
| 本综合场景的真实 LLM 决策、历史向量检索和本地文件执行 | 直连中枢与 HTTP 全流程均已实际通过，不是通用质量认证 |
| 所有输入下稳定生成合法提案、最优规划及长期检索质量 | 未验证；此前两次非法 JSON 和成功场景中的冲突提案仍保留为反例 |
| 真实语音合成、声卡播放、中断后的物理停止效果 | 未运行；真实模式未接语音设备 |
| 外部发邮件/邀请、场地预订或真实活动执行 | 未实现于本场景，未调用、未计为完成 |
| 浏览器 UI 全流程 | 受阻，未运行；当前会话未连接浏览器，未冒充视觉或点击通过 |
| 进程重启恢复、多主体同时写入、无限运行 | 不在单进程、有界内存 v0 范围；替换推理适配器不等同于进程重启 |
| Python 3.10—3.12 等其他版本 | 未执行，本次实际使用 3.13.2 |

证据 JSON 和模型提案包含本场景用户文字及生成正文，用于本地复核；密钥没有送入模型上下文或写入这些报告。模型/API 耗时与输出存在变化，复跑应按新的实际证据判定，不能复用 attempt-04 的成功状态填充实时界面。
