# 真实聊天前端整体验证报告

日期：2026-09-12。项目 `F:\AI\M-Agent`，分支 `refactor/subject-runtime`，Windows / PowerShell，Python `F:\ProgramData\miniconda3\python.exe`（3.13.2）。

源码运行 `attempt-03` 的 **46/46 项必需检查通过**，实际用时 **168.59 秒**。包括 39 项聊天／文件／中枢／工作空间检查，以及 7 项真实 TTS→ASR 回环检查；失败 0、未运行 0。前两次失败现场完整保留。本报告不把静态资源可读取解释为浏览器视觉或点击验收通过。

## 1. 入口与证据

```powershell
& 'F:\ProgramData\miniconda3\python.exe' scripts/validate_chat_frontend.py `
  --url http://127.0.0.1:8770 `
  --output artifacts/chat-validation/attempt-03 `
  --voice
```

服务器为实际 `RealRuntime`，使用专用输出目录 `artifacts/chat-live-attempt03/files`。场景通过公开 HTTP 输入、上传、确认、推理器替换、消息接收确认、文件下载与语音入口运行；模型、embedding、文件执行和语音均未替换成脚本决策。完整输入和步骤见[场景说明](chat-frontend-scenario.md)。

主要证据：

- [results.json](../../artifacts/chat-validation/attempt-03/results.json)：46 项逐项判定、实际值、阶段和最终状态。
- [observed-public-records.json](../../artifacts/chat-validation/attempt-03/observed-public-records.json)：实际消息、收件、动作、请求、流转及同步执行审计。
- [observed-trace.json](../../artifacts/chat-validation/attempt-03/observed-trace.json)：实际中枢事件顺序。
- [last-state.json](../../artifacts/chat-validation/attempt-03/last-state.json)：真实最终状态、API 调用身份与用量。
- [http-requests.json](../../artifacts/chat-validation/attempt-03/http-requests.json)：实际请求路由、状态码、响应类型、长度及 SHA-256。

## 2. 实际系统结果

四条真实用户输入产生三条真实助手消息；“只记录、无需回复”的材料输入保持沉默。普通问候不创建事务或文件。附件检查后恰有两个等待事务，均沿用至确认后的完成阶段，更换无历史推理适配器未清空其身份或版本。

最终 `affair-roster-cleanup` 与 `affair-delivery-note` 均为 `resolved`、版本 3；确认报告通过正式 `EvidenceLink` 同时关联二者。共 10 次主体运行，全部正常提交，实际模型 JSON 错误 0。四份感知信息分别产生四次记忆录入和四次自动检索，共八份成功流转。全部输入及相关执行报告均已可靠接收、来源确认并由主体处理；空闲时无结果容量预留遗留。

真实 LLM 共 32 次调用，实际服务模型均为 `deepseek-v4-pro`；服务返回的用量合计为输入 725,637 token、输出 5,713 token、总计 731,350 token。真实 embedding 共 7 次调用，模型 `text-embedding-v4`，1024 维，服务返回总用量 1,300 token。录入与检索是八个独立逻辑流转，外部 embedding 调用次数受索引是否已有材料等实际行为影响，不能把二者数量等同。全部 39 次外部 API 运输状态成功，调用 ID 和用量保留在最终状态的 `apis` 字段，不包含密钥。

客户端实际观察到 **284 个不同 PSS 帧计数值出现在外部 API I/O 期间**，最终帧计数 1,572。284 是客户端轮询看到的不同帧计数数量，并非声称读取到了每一帧，也不是硬实时节拍保证。

## 3. 46 项逐项结果

下表序号与 [results.json](../../artifacts/chat-validation/attempt-03/results.json) 的 `checks` 顺序一致；机器证据可用英文检查名准确定位，`evidence` 保存实际输入、身份、数量、字节、状态或事件顺序。

| 序号 | 检查名 | 实际检验内容 | 结果 |
| --- | --- | --- | --- |
| 1 | `static_chat_and_monitor_assets` | 主页面、监视页及 JS/CSS/录音 worklet 实际 HTTP 资源 | 通过 |
| 2 | `separate_monitor_document` | 监视窗口拥有独立文档和资源 | 通过 |
| 3 | `fresh_real_runtime` | 初始消息、事务、文件、动作、流转和模型调用均为空 | 通过 |
| 4 | `greeting_input_identity` | 问候输入回执、报告和用户消息身份一致 | 通过 |
| 5 | `greeting_reply_without_affair_or_file` | 真实问候回复，无事务、无文件 | 通过 |
| 6 | `reply_stored_before_client_ack` | 文字先保存，客户端尚未确认收到 | 通过 |
| 7 | `client_ack_is_not_human_read` | 接收确认只改变客户端收件状态，不冒充已读 | 通过 |
| 8 | `stable_input_retry_has_no_extra_effect` | 重复输入身份不增加消息或流转 | 通过 |
| 9 | `conflicting_input_rejected` | 同一输入身份配不同内容明确拒绝 | 通过 |
| 10 | `archive_input_identity` | 归档输入身份可追溯且唯一 | 通过 |
| 11 | `archive_silent_internal_understanding` | 只保存内部理解，合法沉默、不强建事务 | 通过 |
| 12 | `upload_actual_bytes_and_metadata` | 上传后的下载字节、大小、哈希与源内容相同 | 通过 |
| 13 | `upload_retry_has_stable_file_identity` | 上传幂等，实际仓库仅一份源文件 | 通过 |
| 14 | `brief_input_identity` | 附件说明含实际 file_id，用户输入和报告身份相符 | 通过 |
| 15 | `two_waiting_affairs_without_output` | 两项工作等待日期，尚未生成输出文件 | 通过 |
| 16 | `real_csv_inspection_before_wait` | 实际 CSV 5 行、1 重复、1 全空、5 空单元格 | 通过 |
| 17 | `clarification_reply_asks_for_date` | 通过真实文字输出询问日期，未虚构附件 | 通过 |
| 18 | `reasoner_replacement_preserves_workspace` | 空闲更换推理器，事务版本、消息与文件保留 | 通过 |
| 19 | `confirm_input_identity` | 最后确认的唯一报告及用户消息一致 | 通过 |
| 20 | `same_two_affairs_resolved_with_new_versions` | 原有两事务继续，最终均为版本 3 | 通过 |
| 21 | `confirmation_links_both_affairs` | 同一确认报告的正式证据关联覆盖两事务 | 通过 |
| 22 | `exactly_two_new_deliverables` | 只生成清理 CSV 和交付 Markdown 两份输出 | 通过 |
| 23 | `download_bytes_match_execution_metadata` | 实际下载长度和 SHA-256 与执行证据匹配 | 通过 |
| 24 | `clean_csv_has_exact_source_rows_and_preserved_missing_cell` | 三条原始有效记录逐字段一致，缺失值仍为空 | 通过 |
| 25 | `markdown_contains_actual_delivery_facts` | 活动、日期、人数、移除数、待确认人员、真实来源 | 通过 |
| 26 | `original_upload_is_unchanged` | 处理后原始文件逐字节不变 | 通过 |
| 27 | `one_transform_and_one_write_action` | 唯一 CSV 转换动作和唯一 Markdown 写入动作 | 通过 |
| 28 | `actual_transform_counts_and_sources` | 输入 5、输出 3、移除空行 1、重复 1，保留源身份 | 通过 |
| 29 | `prepare_reservation_and_checkpoint_precede_single_dispatch` | 检查点、动作、版本和真实容量预留先于唯一派发 | 通过 |
| 30 | `resolution_follows_reliable_file_results` | 两份文件可靠收件后才出现事务达成检查点 | 通过 |
| 31 | `final_reply_attaches_actual_files` | 最终真实回复附带 CSV 和 Markdown 两个文件身份 | 通过 |
| 32 | `all_assistant_messages_have_reliable_execution_reports` | 每条助手消息都有唯一、已收件并处理的执行报告 | 通过 |
| 33 | `no_replies_to_silent_archive_or_automatic_results` | 共三条助手回复，不为归档或自动结果重复发言 | 通过 |
| 34 | `four_inputs_acked_and_processed` | 四条输入分别唯一、来源已确认、主体已处理 | 通过 |
| 35 | `eight_independent_memory_flows_succeeded` | 四次录入与四次自动检索各自记账、全部成功 | 通过 |
| 36 | `archive_material_really_resurfaced` | 历史名单规则真实检索返回并携带来源身份 | 通过 |
| 37 | `real_llm_and_embedding_calls` | 真实服务调用、模型身份和成功响应可核对 | 通过 |
| 38 | `sampling_during_real_api_io` | 外部调用等待期间 PSS 仍持续形成 | 通过 |
| 39 | `no_leaked_result_reservations` | 空闲时结果预留已释放 | 通过 |
| 40 | `voice_dependencies_ready` | 实际 TTS 环境和本地 ASR 模型可用 | 通过 |
| 41 | `real_tts_operation_and_audio` | 对真实助手文字合成可解码音频并核验下载 | 通过 |
| 42 | `tts_retry_preserves_operation` | 相同 TTS 请求重试保持同一操作与结果 | 通过 |
| 43 | `tts_audio_converted_to_real_pcm_wav` | 实际 MP3 解码并转换为 16 kHz 单声道 PCM16 WAV | 通过 |
| 44 | `real_asr_roundtrip` | 本地 SenseVoice 识别真实生成音频，短句相似度 1.0 | 通过 |
| 45 | `voice_results_reliably_received` | 两份语音终态报告已可靠接收、确认并处理 | 通过 |
| 46 | `voice_does_not_send_unconfirmed_transcript` | 识别稿没有自动变成用户输入或额外助手回复 | 通过 |

## 4. 真实产物与顺序证据

| 文件 | 实际身份 | 字节数 | SHA-256 |
| --- | --- | --- | --- |
| [原始名单](../../artifacts/chat-validation/attempt-03/downloaded-original-before.csv) | `e7f4bab1eae34d25b4dae8686d44e816` | 206 | `3cc1763b85bf908a20a334d472f67887905b89543e80172c2b30193b0652997f` |
| [清理后的名单](../../artifacts/chat-validation/attempt-03/downloaded-cleaned.csv) | `df958a980c36412f8bddda87c3a50547` | 151 | `7e3b1df859da2703907f713d60bd8456fa83cacbab657f46e9d8d78ec2d3c10b` |
| [交付说明](../../artifacts/chat-validation/attempt-03/downloaded-note.md) | `0d35bd9a5d6b4ad9aad508a9ba0768b5` | 318 | `c9677fa82afdfec5f6f3b15d382c8dd6ec19d53380f55a21ad7ba1ffc314aaa5` |

两个写入动作准备时都关联两事务的版本 2，分别真实预留 65,536 字节结果容量。CSV 动作的事件序号为准备 1,099 → 派发 1,117 → 收件 1,120；Markdown 动作为准备 1,248 → 派发 1,282 → 收件 1,285。两事务第一次出现 `resolved` 的检查点事件序号均为 1,421，晚于两份可靠结果收件。这里使用的是实际边界同步观测，不是依据最后回复倒推顺序。

最终助手消息 `50cd4f717f6d4cde9fa0735ee965db52` 的 `attachments` 同时包含两个真实输出身份；实际文件都可经原前端下载入口读取。

## 5. 真实语音及边界

TTS 上游为 [rany2/edge-tts](https://github.com/rany2/edge-tts)，ASR 上游为 [k2-fsa/sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx)，本地运行 SenseVoice 模型。本次从真实助手消息“你好，已经可以开始文件工作了。”生成音频，再用该音频进行本地识别。

| 产物／结果 | 实际证据 |
| --- | --- |
| [实际 MP3](../../artifacts/chat-validation/attempt-03/actual-reply.mp3) | 19,152 字节，3.192 秒；SHA-256 `1c546b2e9cd8866ff253b6cd44fca77cf421ddea56e9c7e87c719cb32e458b73` |
| TTS 公开操作身份 | `2996779b736843129f96da8de71889d6`；相同请求重试保持该身份 |
| [转换后的 WAV](../../artifacts/chat-validation/attempt-03/actual-reply-16khz.wav) | 102,188 字节，16 kHz、单声道 PCM16；SHA-256 `4a778d82602c050b44523e9cf93258b70bf17116e531f57d61751e5381f2413d` |
| ASR 公开操作身份 | `de6f8bc9dfad47069f43b8a84098f8d7`；backend 为 `sherpa-onnx/SenseVoice` |
| 实际识别文字 | `你好，已经可以开始文件工作了。`；去除标点后的字符相似度 1.0 |

识别结果只是待用户确认的草稿，两个语音操作没有增加用户消息、助手回复或文件工作产物。TTS 效果记录 `audio_produced=true`，本地进程已结束；远端停止状态保留 `null`，没有伪造扬声器播放或人已听到的证据。

**未验证且不计为通过：**浏览器实际渲染与点击、真人麦克风采集、扬声器播放效果、任意口音／噪声／长音频的识别质量。此次是实际合成音频的识别回环，不能推广为语音设备或普遍语言理解质量已验收。

## 6. 失败、修正与复验

| 运行 | 实际结果 | 发现与修正 |
| --- | --- | --- |
| [attempt-01](../../artifacts/chat-validation/attempt-01/results.json) | 140.27 秒；14 通过、1 失败、31 未运行 | 模型把文件能力名填作受控服务方法，后续重复读取工作空间；未建立两项等待事务。增加泛化的“服务—能力”调用层级、真实文件身份边界及准备／派发示例，并改进拒绝后的修正信息；严格解码器不放宽。 |
| [attempt-02](../../artifacts/chat-validation/attempt-02/results.json) | 155.26 秒；20 通过、1 失败、25 未运行 | 已有正确文件和事务推进，但正式证据关联只覆盖一项事务；独立只读复核另发现最终消息只附 Markdown、遗漏 CSV。保留正式 `EvidenceLink` 检查，补充泛化的证据关联和完整交付闭环要求；不以文件落盘替代用户交付，不减少附件断言。 |
| [attempt-03](../../artifacts/chat-validation/attempt-03/results.json) | 168.59 秒；46 通过、0 失败、0 未运行 | 同样输入、同样严格检查，全新实例从头运行，通过全部聊天、文件、机制及语音回环检查。 |

前两次失败报告未删除、未覆盖，也未以事后只读复核改写为通过。每次使用新的运行目录和证据目录。没有测试脚本替模型创建事务、补齐证据关联、附加文件或发送回复。

## 7. 安装版与最终回归

隔离安装版真实 HTTP 场景 **38/38通过，115.98秒**，证据见 [installed-legacy-web-final/results.json](../../artifacts/chat-validation/installed-legacy-web-final/results.json)。使用 `.venv-v0/Scripts/python.exe -I -m m_agent.web.server --port 8771 --env F:\AI\M-Agent\.env --output F:\AI\M-Agent\artifacts\chat-installed-final\files` 启动，客户端命令为：

```powershell
& 'F:\ProgramData\miniconda3\python.exe' scripts/validate_real_web.py --url http://127.0.0.1:8771 --output artifacts/chat-validation/installed-legacy-web-final
```

该场景保留原三段发布会输入及全部机制要求，另验监视资源、正式消息和文件附件。实际23次LLM、5次embedding、6条自动流转、6次主体运行；run-4身份冲突后释放，后续运行依据原效果接续。实际顺序为 `artifact.publish → artifact.read → message.send`，唯一文件599字节、SHA-256为 `4ea4f618daf4ce00c96dba7a276b8bc6a34980e0f4fd026d18ecd9c056c8aec8`，助手消息真实附带该文件。客户端没有浏览器渲染，交付账本保持 `stored`，没有伪造客户端收到或用户已读。

第一次安装版运行 [installed-legacy-web](../../artifacts/chat-validation/installed-legacy-web/results.json) 在87.02秒后失败：前30项通过，正式助手文件消息缺失，后续未运行。实际文件已生成，但没有 `message.send` 动作。补充通用交付收尾要求后，以上同一严格场景从新实例完整通过；原失败没有删除或改写。

最终完整回归 `scripts/validate_v0.py --output artifacts/validation-chat-release` **196/196通过**，含S1—S9全部31变体；另执行 `--scenarios-only --output artifacts/validation-chat-delivery-scenarios` **31/31通过**。`scripts/check_installation_v0.py --output artifacts/installation-chat-release` 的离线构建、隔离安装、pip check、CLI、七份静态资源全部通过。真实网络验收与机制回归分别记录。

38项安装版真实场景通过后，只修改客户端三个边界：无处理要求的附件不能发送；空识别结果明确结束并允许重录；后端实例变化时释放录音并使旧语音回调失效。`node scripts/check_frontend_edges.cjs --output artifacts/chat-validation/frontend-edge-check.json` **8/8通过**，执行的是最终app.js函数，DOM、时间、授权和HTTP边界受控，不属于浏览器或真实设备验收。后端代码未改；这些修正重新打包并复验完整回归，最终63份包内Python/静态文件与源码、隔离安装内容一致，两个实际服务的七份HTTP资源与最终包内容一致。

最终运行代码摘要：`6b10833bd7152fdeface1a055aa6b3ffb76423ece7e2997dc067122a48680d2b`；wheel摘要：`9c9878b52bcc6974d3f96ac52ecfc9a6d3e50095cc1a9ad814c2cf7f1d3c4cb5`。详见[最终交付核对](../../artifacts/workspace-live/delivery-final-check.json)和[前端边界检查](../../artifacts/chat-validation/frontend-edge-check.json)。

## 8. 可用服务与未验证项目

当前主界面 `http://127.0.0.1:8765`，独立监视窗口 `http://127.0.0.1:8765/monitor`；全新真实工作空间位于 `artifacts/workspace-live`，未填入测试历史。最终资源、实际空态与语音就绪检查见 [delivery-final-check.json](../../artifacts/workspace-live/delivery-final-check.json)。原演示状态及文件保留。已通过完整场景的8770实例也保留，展示的是实际运行结果。安装验证用8771进程已按身份核对后停止，最终状态与文件保留。

浏览器连接返回空列表，创建iab返回 `Browser is not available: iab`；浏览器视觉、点击、真人麦克风和扬声器均未运行，不计入任何通过数。真实合成/识别结果只确认本次音频回环。默认前端不注册模拟语音；当前有界单工作空间不支持进程重启后恢复消息和事务，实际文件保留。
