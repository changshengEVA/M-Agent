# 真实语音接入

真实模式注册执行类 `execution.voice`，使用公开能力 `voice.synthesize` 与 `voice.transcribe`。普通回复通过文字消息能力交付；点击朗读才请求语音。原有无声模拟子系统仅保留在离线机制回归中，不在真实前端组装中注册。

## GitHub 项目与选择

| 用途 | 实际采用 | 原因与边界 |
| --- | --- | --- |
| 中文朗读 | [rany2/edge-tts](https://github.com/rany2/edge-tts)，7.2.8 | 上游 Python 客户端接 Edge 在线 TTS，无需另配 API key，实际输出可解码 MP3。默认 `zh-CN-XiaoxiaoNeural`。文本会发给在线服务；服务变化或网络失败会报告失败，不切成模拟音频。 |
| 语音识别 | [k2-fsa/sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx)，1.13.8，CPU | 官方有 Windows CPython 3.13 wheel；使用固定 SenseVoice int8 ONNX 模型，单次本地识别无需联网，不引入完整 PyTorch。 |
| 识别模型 | [官方 SenseVoice 模型与 Python 用法](https://github.com/k2-fsa/sherpa/blob/master/docs/source/onnx/sense-voice/pretrained.rst) | 选择 `sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17`，支持中英日韩粤、标点和 ITN。约 228 MiB 模型，压缩下载 163,002,883 字节，适合当前 Windows CPU 实验环境。 |
| 音频解码 | [python-soundfile](https://github.com/bastibe/python-soundfile)，0.14.0 | TTS 成功前实际解码检查帧数和时长；验收将实际 MP3 解码、重采样成输入 WAV。 |

这是一套按下录音、停止后识别，以及按需朗读的真实语音功能。未实现持续全双工通话、回声消除或真人音色克隆。

`edge-tts` 上游主许可证为 [LGPL v3](https://github.com/rany2/edge-tts/blob/master/LICENSE)，其字幕模块另用 MIT；`sherpa-onnx` 为 [Apache 2.0](https://github.com/k2-fsa/sherpa-onnx/blob/master/LICENSE)。下载模型自带 LICENSE 指向 [FunASR 的模型许可说明](https://github.com/modelscope/FunASR#license)，模型权重和工具代码的许可应分别核对。本次安装将完整模型包的许可证保留在模型目录，依赖独立安装，没有将模型或第三方库复制进 M-Agent wheel。

## 安装与复现

当前实际验证环境是 Windows x64 / Python 3.13.2。项目主运行时仍只有标准库；可选语音依赖隔离在 `.venv-voice`，完整版本固定在 `config/voice-requirements.txt`。

```powershell
Set-Location F:\AI\M-Agent
& F:\ProgramData\miniconda3\python.exe scripts/setup_voice.py
& F:\ProgramData\miniconda3\python.exe scripts/validate_real_voice.py --output artifacts/voice/validation-new
& F:\ProgramData\miniconda3\python.exe -m unittest discover -s tests -p test_voice.py -v
```

安装脚本仅从 PyPI 获取固定 Python 依赖，从官方 GitHub release 获取模型，验证下载大小与 GitHub release 的 SHA256，再仅解包已验证目录内的普通文件。不会执行模型包中的 Python 脚本。

固定模型下载地址：
`https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17.tar.bz2`

固定 SHA256：`7d1efa2138a65b0b488df37f8b89e3d91a60676e416f515b952358d83dfd347e`。

安装证据 `artifacts/voice/setup.json` 包含依赖版本、下载摘要以及实际模型和词表的大小/摘要。`.venv-voice` 与 `artifacts` 均被 Git 忽略。缺依赖或模型时文字/文件功能仍能启动，语音明确显示不可用并提示执行安装脚本；没有假成功或模拟回退。

## 接口与职责

```python
from m_agent.voice import VoiceConfig, VoiceService
from m_agent.subsystems.execution.voice import VoiceSubsystem, register_voice_schemas

service = VoiceService(VoiceConfig.from_project(project_root), output_dir)
register_voice_schemas(registry.schemas)
registry.register_execution(VoiceSubsystem(service, schemas=registry.schemas))
```

- `VoiceService.store_wav(bytes)` 校验并保存 PCM16、单声道、16 kHz 的实际 WAV，返回稳定 `audio_id`、字节数、SHA256、帧数和时长。只接受 0.1—45 秒，单文件至多 2 MiB。
- `voice.transcribe(VoiceTranscriptionArguments(audio_id))` 通过中枢网关请求本地识别，完成报告返回实际文本。结果由前端回填编辑框，用户确认后发送，才成为文字感知输入。
- `voice.synthesize(VoiceSynthesisArguments(text, message_id=None))` 通过中枢网关提交后台工作，至多 2000 字符。完成报告返回实际 MP3 的 `audio_id`、类型、字节数、摘要、解码时长及关联消息 ID；结果 `text` 是实际提交的合成原文，ASR 的 `text` 则是模型实际识别结果。
- `service.read_audio(audio_id)` 仅查已登记文件，重新核对受控目录、大小和摘要；不接受用户文件路径。
- `service.snapshot()` 提供已安装状态、容量和实际工作记录，供独立监视窗口观察。

宿主发起的朗读/识别使用中枢 `gateway.invoke` 的 host 路径，保留请求意图和可靠结果预留。责任主体如需自主调用，则仍受 `prepare_action`、`invoke_action`、凭据、版本和预算规则约束。语音子系统拥有实际执行状态，中枢负责收件、确认和调度，不让前端写入预期成功状态。

## 执行与取消

所有音频 I/O、联网和模型加载在所属子进程运行；主事件循环继续 PSS 采样。Windows 虚拟环境的 `python.exe` 是重定向启动器，因此服务从 `pyvenv.cfg` 解析实际 base Python，直接启动该进程并加载隔离依赖目录，保证被登记和终止的 PID 就是实际 worker。固定 worker 不派生其他进程，不用 shell，不继承 LLM/embedding API 密钥。

保留最多 64 个稳定请求、128 个音频文件、2 个并发执行；每个工作最多 90 秒。TTS 在启动前预留音频位置，上传也计入同一容量，重启后已有音频文件继续占用磁盘容量。满额时明确拒绝新工作，不静默覆盖旧音频。进程重启后的会话和请求恢复不在本版范围。

取消首先只设置 `cancel_requested`；所属工作实际退出后才报告 `local_stop_confirmed`。对于在线 TTS，停止本地进程不能证明远端停止，`remote_stop_confirmed` 保持 `null`。本地 ASR 无远程执行。已合成音频保留，取消与最终元数据发布竞态中也记录实际音频效果；取消等待者不会取消所属执行。

音频生成成功不表示浏览器播放成功，更不表示用户已听见。浏览器播放/暂停/结束由实际 `<audio>` 事件呈现。麦克风权限、设备采集质量、扬声器与真人听感需要浏览器和真实设备现场验证，不用 TTS→ASR 回环替代。
