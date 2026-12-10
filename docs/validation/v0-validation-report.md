# M-Agent v0 验收报告

日期：2026-09-12。**v0 运行机制及 S1—S9 场景验收完成。**

实际环境：Windows / PowerShell，Python 3.13.2（`F:\ProgramData\miniconda3\python.exe`）。分支 `refactor/subject-runtime`，保留全部有效未提交成果；本任务未提交、推送或发布。

初次机制验收完整回归 **107/107 通过**，其中整体验证 **31/31 通过**；独立场景入口另跑 31/31 通过。失败、跳过、预期失败、未运行或受阻的首版必需场景均为 0。当时真实模型与设备未运行，未计入机制通过。

追加真实 API 与前端后，最终完整回归 **160/160 通过**，S1—S9 独立入口 **31/31 通过**，没有跳过项。新证据见 [最终回归](../../artifacts/validation-with-real/results.json)、[独立场景](../../artifacts/validation-scenarios-with-real/results.json)及[安装复验](../../artifacts/installation-with-real/results.json)。真实 LLM/embedding/文件效果另由[真实验收报告](real-v0-validation-report.md)记录，浏览器视觉/点击受连接条件限制，未计为通过。

追加版本的 `runtime_tree_sha256=ad5cea6cb25a08deeac08adf13e36de9740d7e974c40a895c77826cc1c68d9fe`，wheel SHA256 为 `0338f186ef058eec393adb82ce817ec452cb4735886121c38ad3bc405c624e4b`。下面保留初次107项验收的命令、摘要与逐场景记录，方便追溯。

## 命令与证据

在 `F:\AI\M-Agent` 执行：

```powershell
$python = 'F:\ProgramData\miniconda3\python.exe'
& $python scripts/validate_v0.py
& $python scripts/validate_v0.py --scenarios-only --output artifacts/validation-scenarios
& $python scripts/check_installation_v0.py
& $python -m compileall -q src tests scripts examples config
```

| 检查 | 实际结果 | 证据 |
| --- | --- | --- |
| 修改前独立子系统/注册基线 | 25 项通过 | [进度记录](../implementation/v0-progress.md) |
| 最终完整回归 | 107 项通过 | [逐测试 JSON](../../artifacts/validation/results.json)、[UTF-8 日志](../../artifacts/validation/tests.log) |
| 独立整体验证入口 | 31 项通过 | [场景运行 JSON](../../artifacts/validation-scenarios/results.json) |
| 离线构建、干净虚拟环境安装、pip check | 全部退出码 0 | [安装结果及命令](../../artifacts/installation/results.json) |
| 安装后的 `python -I -m m_agent` | 4 个实例能力目录 | [输出](../../artifacts/installation/capabilities.stdout.txt) |
| 安装后的 `python -I -m m_agent demo` | 主体提交事务 resolved；1 份模拟播放完成证据；stop=stopped | [演示 JSON](../../artifacts/installation/demo.stdout.txt) |
| 原独立子系统演示 | 退出码 0 | [输出](../../artifacts/installation/legacy-demo.stdout.txt) |
| 源码、测试、脚本与示例编译 | 退出码 0 | `compileall -q` 实际执行，无编译错误 |

验收器拒绝将 skip、xfail、unexpected success 计为通过；失败返回非零退出码。场景文件带本次 `validation_run_id`，不会借用旧运行证据。每份证据包含配置、时钟起点、PSS、来源与流转引用、工作空间版本、预留、主体运行、命令和设备模拟计数。

代码基线 HEAD：`11246c788768bd4204961f13b5bd4781a5f42f45`；该 HEAD 不包含本次未提交实现，因此同时记录可复查代码摘要：

```text
runtime_tree_sha256=fab7861b5fb5dd7dcf4e38c19af78b91cd34ee8098f4b3c8bc2b6a26722979d4
wheel_sha256=7ca68bc48d393c28b80fba983b4692bd765f1e36e15a8d4b58c11ad93e72523b
```

摘要覆盖 `src/tests/scripts/config/pyproject.toml`，文档后续记录不改变运行代码摘要；完整状态、时间和源树摘要见结果 JSON。

## 逐场景结论

| 场景 | 核验重点 | 已执行变体 | 状态 |
| --- | --- | --- | --- |
| S1 | 类别展开、独立录入/浮现、部分结果与十次非收敛采样 | 6 | 通过 |
| S2 | 一条变化关联多个事务、时间直接结果、无会话缓存接续与沉默 | 2 | 通过 |
| S3 | 意图先保存、三处中断、原请求接续/放弃、旧凭据拒绝 | 4 | 通过 |
| S4 | 取消接纳/未知/实际终态、完成竞争、目标判断与再次行动 | 2 | 通过 |
| S5 | 累计阈值、缓存重评估、终态清理与已分配快照保留 | 2 | 通过 |
| S6 | 拒收时PSS、精确丢确认、两路结果竞态、满载结果预留 | 4 | 通过 |
| S7 | 先到/合并条件、失败终态、中断暂存、有限链及新输入 | 6 | 通过 |
| S8 | 对象版本、独立新收件、原子失败、命令保留与固定分页 | 3 | 通过 |
| S9 | 最后输入依赖收尾、300ms整体预算、取消等待及接续停止 | 2 | 通过 |

以下每行对应一次独立新建环境的自动测试，具体断言就在所链接的测试文件内；原始证据链接逐条对应本次完整回归。

| 场景变体/测试 | 状态 | 测试代码 | 原始证据 |
| --- | --- | --- | --- |
| `test_S1_empty_candidates_are_terminal_response` | 通过 | [test_integrated_scenarios.py](../../tests/test_integrated_scenarios.py) | [JSON](../../artifacts/validation/scenarios/test_S1_empty_candidates_are_terminal_response.json) |
| `test_S1_ingest_before_retrieve_and_identical_text_identity` | 通过 | [test_integrated_scenarios.py](../../tests/test_integrated_scenarios.py) | [JSON](../../artifacts/validation/scenarios/test_S1_ingest_before_retrieve_and_identical_text_identity.json) |
| `test_S1_new_members_expand_to_twenty_four_flows` | 通过 | [test_integrated_scenarios.py](../../tests/test_integrated_scenarios.py) | [JSON](../../artifacts/validation/scenarios/test_S1_new_members_expand_to_twenty_four_flows.json) |
| `test_S1_retrieve_before_ingest` | 通过 | [test_integrated_scenarios.py](../../tests/test_integrated_scenarios.py) | [JSON](../../artifacts/validation/scenarios/test_S1_retrieve_before_ingest.json) |
| `test_S1_subject_handles_partial_and_late_candidates` | 通过 | [test_integrated_scenarios.py](../../tests/test_integrated_scenarios.py) | [JSON](../../artifacts/validation/scenarios/test_S1_subject_handles_partial_and_late_candidates.json) |
| `test_S1_without_subject_partial_ten_frames` | 通过 | [test_integrated_scenarios.py](../../tests/test_integrated_scenarios.py) | [JSON](../../artifacts/validation/scenarios/test_S1_without_subject_partial_ten_frames.json) |
| `test_S2_input_can_be_absorbed_without_creating_an_affair` | 通过 | [test_integrated_workspace_scenarios.py](../../tests/test_integrated_workspace_scenarios.py) | [JSON](../../artifacts/validation/scenarios/test_S2_input_can_be_absorbed_without_creating_an_affair.json) |
| `test_S2_multi_affair_direct_result_silent_and_fresh_context` | 通过 | [test_integrated_workspace_scenarios.py](../../tests/test_integrated_workspace_scenarios.py) | [JSON](../../artifacts/validation/scenarios/test_S2_multi_affair_direct_result_silent_and_fresh_context.json) |
| `test_S3_A_prepared_action_abandon_releases_reservation` | 通过 | [test_integrated_scenarios.py](../../tests/test_integrated_scenarios.py) | [JSON](../../artifacts/validation/scenarios/test_S3_A_prepared_action_abandon_releases_reservation.json) |
| `test_S3_A_prepared_action_resumes_same_request` | 通过 | [test_integrated_scenarios.py](../../tests/test_integrated_scenarios.py) | [JSON](../../artifacts/validation/scenarios/test_S3_A_prepared_action_resumes_same_request.json) |
| `test_S3_B_accepted_receipt_lost_does_not_duplicate_playback` | 通过 | [test_integrated_scenarios.py](../../tests/test_integrated_scenarios.py) | [JSON](../../artifacts/validation/scenarios/test_S3_B_accepted_receipt_lost_does_not_duplicate_playback.json) |
| `test_S3_C_receipt_before_commit_keeps_effects_and_reassigns_input` | 通过 | [test_integrated_scenarios.py](../../tests/test_integrated_scenarios.py) | [JSON](../../artifacts/validation/scenarios/test_S3_C_receipt_before_commit_keeps_effects_and_reassigns_input.json) |
| `test_S4_cancel_acceptance_unknown_then_actual_cancel` | 通过 | [test_integrated_scenarios.py](../../tests/test_integrated_scenarios.py) | [JSON](../../artifacts/validation/scenarios/test_S4_cancel_acceptance_unknown_then_actual_cancel.json) |
| `test_S4_completion_wins_cancel_but_goal_waits_for_location` | 通过 | [test_integrated_scenarios.py](../../tests/test_integrated_scenarios.py) | [JSON](../../artifacts/validation/scenarios/test_S4_completion_wins_cancel_but_goal_waits_for_location.json) |
| `test_S5_cumulative_threshold_cache_reevaluation_and_sampling` | 通过 | [test_integrated_scenarios.py](../../tests/test_integrated_scenarios.py) | [JSON](../../artifacts/validation/scenarios/test_S5_cumulative_threshold_cache_reevaluation_and_sampling.json) |
| `test_S5_terminal_suppresses_delayed_state_and_preserves_assigned_snapshot` | 通过 | [test_integrated_scenarios.py](../../tests/test_integrated_scenarios.py) | [JSON](../../artifacts/validation/scenarios/test_S5_terminal_suppresses_delayed_state_and_preserves_assigned_snapshot.json) |
| `test_S6_direct_result_arrives_before_sample_once` | 通过 | [test_integrated_scenarios.py](../../tests/test_integrated_scenarios.py) | [JSON](../../artifacts/validation/scenarios/test_S6_direct_result_arrives_before_sample_once.json) |
| `test_S6_failed_receipt_keeps_observation_and_ack_loss_is_idempotent` | 通过 | [test_integrated_scenarios.py](../../tests/test_integrated_scenarios.py) | [JSON](../../artifacts/validation/scenarios/test_S6_failed_receipt_keeps_observation_and_ack_loss_is_idempotent.json) |
| `test_S6_result_reservation_survives_new_work_capacity_pressure` | 通过 | [test_integrated_scenarios.py](../../tests/test_integrated_scenarios.py) | [JSON](../../artifacts/validation/scenarios/test_S6_result_reservation_survives_new_work_capacity_pressure.json) |
| `test_S6_sample_arrives_before_direct_result_once` | 通过 | [test_integrated_scenarios.py](../../tests/test_integrated_scenarios.py) | [JSON](../../artifacts/validation/scenarios/test_S6_sample_arrives_before_direct_result_once.json) |
| `test_S7_condition_precedes_registration_and_failure_satisfies_other_wait` | 通过 | [test_integrated_scenarios.py](../../tests/test_integrated_scenarios.py) | [JSON](../../artifacts/validation/scenarios/test_S7_condition_precedes_registration_and_failure_satisfies_other_wait.json) |
| `test_S7_persistent_reasoning_failure_has_finite_retry_budget` | 通过 | [test_integrated_scenarios.py](../../tests/test_integrated_scenarios.py) | [JSON](../../artifacts/validation/scenarios/test_S7_persistent_reasoning_failure_has_finite_retry_budget.json) |
| `test_S7_staged_continuations_do_not_survive_interrupted_commit` | 通过 | [test_integrated_scenarios.py](../../tests/test_integrated_scenarios.py) | [JSON](../../artifacts/validation/scenarios/test_S7_staged_continuations_do_not_survive_interrupted_commit.json) |
| `test_S7_three_run_chain_budget_and_independent_new_input` | 通过 | [test_integrated_scenarios.py](../../tests/test_integrated_scenarios.py) | [JSON](../../artifacts/validation/scenarios/test_S7_three_run_chain_budget_and_independent_new_input.json) |
| `test_S7_two_satisfied_conditions_consumed_once` | 通过 | [test_integrated_scenarios.py](../../tests/test_integrated_scenarios.py) | [JSON](../../artifacts/validation/scenarios/test_S7_two_satisfied_conditions_consumed_once.json) |
| `test_S7_unchanged_release_has_finite_retry_budget` | 通过 | [test_integrated_scenarios.py](../../tests/test_integrated_scenarios.py) | [JSON](../../artifacts/validation/scenarios/test_S7_unchanged_release_has_finite_retry_budget.json) |
| `test_S8_bounded_context_fixed_pages_refresh_and_expired_cursor` | 通过 | [test_integrated_workspace_scenarios.py](../../tests/test_integrated_workspace_scenarios.py) | [JSON](../../artifacts/validation/scenarios/test_S8_bounded_context_fixed_pages_refresh_and_expired_cursor.json) |
| `test_S8_independent_ingress_does_not_invalidate_object_version` | 通过 | [test_integrated_workspace_scenarios.py](../../tests/test_integrated_workspace_scenarios.py) | [JSON](../../artifacts/validation/scenarios/test_S8_independent_ingress_does_not_invalidate_object_version.json) |
| `test_S8_stale_final_commit_is_atomic_and_command_effect_survives` | 通过 | [test_integrated_workspace_scenarios.py](../../tests/test_integrated_workspace_scenarios.py) | [JSON](../../artifacts/validation/scenarios/test_S8_stale_final_commit_is_atomic_and_command_effect_survives.json) |
| `test_S9_cancelled_shutdown_waiter_keeps_owned_cleanup` | 通过 | [test_integrated_scenarios.py](../../tests/test_integrated_scenarios.py) | [JSON](../../artifacts/validation/scenarios/test_S9_cancelled_shutdown_waiter_keeps_owned_cleanup.json) |
| `test_S9_overall_shutdown_budget_preserves_last_input_and_unknown_operation` | 通过 | [test_integrated_scenarios.py](../../tests/test_integrated_scenarios.py) | [JSON](../../artifacts/validation/scenarios/test_S9_overall_shutdown_budget_preserves_last_input_and_unknown_operation.json) |

## 实现与修订

三份 v0 基线已接通完整系统，组件与默认配置见[运行实现说明](../implementation/runtime-v0.md)，容量计费见[工作空间容量说明](../implementation/workspace-capacity-v0.md)。测试只用脚本替换模型决策，设备/协议/存储屏障只替换规定的外部与故障边界；结果由真实中枢、工作空间和主体服务产生。

初轮测试发现确认参数类型、停止参数顺序、小上下文元数据挤占正文、存储时钟混用、重复成功确认、拒绝后重试未重新预留及未收件结果从审计读出口泄漏等问题，已修复并复验。没有删除场景、跳过断言或把未知改成成功。设计职责未改变；文档澄清继续条件 `not_before` 使用同一宿主的单调秒数，补充组件实现位置与元数据容量，保留修订理由和设计历史。

## 未验证的外部能力与首版边界

| 能力 | 状态 | 原因/边界 |
| --- | --- | --- |
| 真实模型理解、取舍及规划质量 | 指定真实综合场景另验通过；通用质量未验证 | 本报告的机制场景使用脚本；真实模型结果见追加报告 |
| 真实语音合成与本地识别 | 追加真实场景 18/18 通过 | GitHub Edge TTS + SenseVoice，见[真实语音验收](voice-v0-validation-report.md)；原机制场景仍用可控适配器 |
| 真人麦克风、声卡播放及听感 | 未验证 | 浏览器连接不可用，音频回环不替代实体设备验证 |
| 语义嵌入模型检索质量 | 指定真实综合场景另验通过；长期质量未验证 | 原离线机制用词项检索，追加真实组装使用阿里云 embedding |
| 持久化恢复、热插拔、多主体并发、长期归档 | 不在 v0 范围 | 单进程有界内存不承诺重启或无限运行 |
| Python 3.10—3.12 等其他版本 | 未运行 | 声明要求 >=3.10，实际执行环境为 3.13.2 |

没有需要用户补充外部信息才能完成的首版机制验收阻塞。上述外部效果与扩展能力不计为已验证。

## 对话、文件工作与真实语音追加回归（2026-09-12）

`scripts/validate_v0.py --output artifacts/validation-chat-release`：**196/196 通过，S1—S9 共 31 个场景变体全部通过，0 跳过/未通过**。保留本报告原机制场景证据，最终代码对应的新结果与场景快照见 `artifacts/validation-chat-release/results.json` 和 `scenarios/`。另以 `--scenarios-only --output artifacts/validation-chat-delivery-scenarios` 独立复验，31/31 通过。

新增验证覆盖正式文字发送、客户端接收与用户已读区分、无事务问答、请求重放、文件真实上传/读取/检查/去重/合并/版本保留、原 Markdown 交付读回、真实语音进程的可控外部边界、HTTP 入参/身份/下载，以及语音完成后沿原网关请求核对。实际 LLM 综合对话验收单独执行，失败与未运行不混入上述机制回归通过数。

`scripts/check_installation_v0.py --output artifacts/installation-chat-release`：离线 wheel 构建、隔离安装、pip check、隔离导入、原 CLI 演示及七份已安装前端资源检查通过。真实模型/HTTP 安装后验证另记，不用离线安装冒充外部调用成功。

最终运行代码 `runtime_tree_sha256` 为 `6b10833bd7152fdeface1a055aa6b3ffb76423ece7e2997dc067122a48680d2b`。实际聊天综合场景 46/46 通过，安装版真实HTTP场景38/38通过，真实语音专项18/18通过，追加前端边界函数检查8/8通过；详见[聊天验收报告](chat-frontend-validation-report.md)和[语音验收报告](voice-v0-validation-report.md)。
