# 真实语音验证报告

日期：2026-09-12。实际环境：Windows x64，`F:\ProgramData\miniconda3\python.exe` 3.13.2。

语音运行机制和真实音频回环验证通过：**18/18**，`artifacts/voice/final-compact/results.json`，6.43 秒。边界回归 **11/11**，0 跳过。麦克风采集、浏览器实际播放与真人听感未在这项回环测试中运行，不计为通过。

## 实际外部执行

合成原文：`你好，这是真实语音验证。请记住，会议安排在明天下午三点。`

- 真实 Edge TTS，`zh-CN-XiaoxiaoNeural`，实际 MP3 **38,880 字节、6.48 秒**。
- 文件：`artifacts/voice/final-compact/spoken.mp3`，SHA256 `aae3d93623818437f5fe74875a5fd3f38d955f5e22ca13abd1ce67d4b7d303b5`。
- 使用真实解码器读取 MP3 并重采样为 PCM16 / mono / 16 kHz：`spoken-16k.wav`，通过公开 WAV 上传存储边界提交。
- 本地 SenseVoice 的实际识别：`你好，这是真实语音验证。请记住，会议安排在明天下午3点。`
- TTS 实际工作区间内 **78 次 PSS 采样**，不等待音频完成。
- 第二次 ASR 在所属实际进程 PID 124488 启动后取消；先接纳取消，再确认进程退出并可靠收到 cancelled 报告，退出码 1。

以上请求均经真实 `ControlCenter.gateway`、工作空间请求/结果预留、`VoiceSubsystem` 和真实 worker。没有脚本替代模型识别结果，也没有预先写入中枢成功状态。此项单独验证不运行责任主体；主体、聊天与文件的综合路径由整体验证入口负责。

## 逐项结果

| 检查 | 状态 | 证据 |
| --- | --- | --- |
| 真实中枢启动 | 通过 | results.json / checks / center_started |
| 重复请求保持身份、只派发一次 | 通过 | stable_request_deduplicated、requests |
| Edge 实际合成成功 | 通过 | synthesis_report、voice.operations |
| 实际 MP3 字节/摘要核对 | 通过 | actual_mp3_hash_verified、spoken.mp3 |
| 真实解码时长及合成原文对应 | 通过 | tts_has_real_decoded_duration_and_source_text |
| 本地完成不冒充用户听见或远端停止 | 通过 | local_completion_does_not_claim_listening_or_remote_stop |
| 实际语音执行期间独立采样 | 通过 | pss_sampled_while_work_progressed / 78 |
| 完成后取消保留已产生音频 | 通过 | cancel_finished_preserves_effect |
| TTS 报告可靠收件 | 通过 | tts_report_reliably_received、inbox |
| 本地模型实际识别成功 | 通过 | actual_local_asr_succeeded、transcription_report |
| 识别到实际语音关键内容 | 通过 | asr_recognized_actual_spoken_content |
| ASR 报告可靠收件 | 通过 | asr_report_reliably_received、inbox |
| 两个原请求对应两个结果 | 通过 | two_real_requests_two_reports |
| 真实注册表无模拟语音 | 通过 | no_simulated_speech_registered |
| 音频容量预留释放 | 通过 | audio_reservations_released |
| 真实进程启动后取消先接纳 | 通过 | real_worker_cancel_accepted_separately |
| 实际停止和取消请求分别确认 | 通过 | real_worker_actual_stop_confirmed、cancelled_report |
| 取消结果可靠收件 | 通过 | cancellation_report_reliably_received |
| 真人麦克风采集及识别质量 | 未运行 | 本项输入是实际生成语音，不是真人录音 |
| 浏览器点击、扬声器播放、真人听感 | 未运行 | 不用音频解码成功替代设备测试 |
| 连续全双工语音对话 | 不在本版范围 | 当前是录音后识别和按需朗读 |

全部 checks、实际语音 operation、PID、退出码、请求、收件与中心 trace 在结果 JSON 中保留。`tests/test_voice.py` 的 11 项本地回归使用明确进程退出屏障，只替代外部进程边界，覆盖上传格式/哈希、跨启动磁盘容量、无依赖显式失败、非法参数、稳定请求身份、容量预留、取消接纳与退出区分、取消等待者保留执行、已产音频保留、ASR 结果与可靠确认以及紧凑 PSS 截断。

## 失败与修订

1. 普通沙箱联网安装返回 WinError 10013；依用户已授权的实际接入任务获准联网后，隔离依赖安装、下载 SHA256 与 pip check 均通过。
2. 首轮脚本使用错误配置名 `sample_interval_ms`，启动前失败；改为实际 `sampling_interval_ms`。此轮无完整结果 JSON，不冒充成功记录。
3. `attempt-02` 的 PSS 检查误用不存在的 `sequence`；改用真实帧字段，随后增强为语音工作实际时间区间内的 trace 采样计数。
4. `attempt-03` 的真实合成和识别均成功，但关键内容断言固定“三点”，与 SenseVoice `use_itn=True` 的标准“3点”不一致。仅把该数字做等价规范化，其余关键字、真实音频/哈希、实际成功报告要求不变；失败证据保留。
5. `attempt-04` 18/18 通过；之后新增原文溯源字段、紧凑 PSS 状态和对应回归，`final-source-text`、`final-compact` 再次18/18。所有记录保留，默认验证也拒绝覆盖非空输出目录。

安装及来源说明见 [voice-v0.md](../implementation/voice-v0.md)。复现命令：

```powershell
Set-Location F:\AI\M-Agent
& F:\ProgramData\miniconda3\python.exe scripts/setup_voice.py
& F:\ProgramData\miniconda3\python.exe -m unittest discover -s tests -p test_voice.py -v
& F:\ProgramData\miniconda3\python.exe scripts/validate_real_voice.py --output artifacts/voice/reproduction-new
```
