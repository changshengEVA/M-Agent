# M-Agent

**M-Agent 以“主体智能持续存在”为核心，探索并实现承载这种持续性的 Agent 运行架构。**

项目关注的是：主体智能如何在环境不断变化、单次推理不断结束的过程中，保留已有理解与活动联系，形成、维持或调整关注，并在需要时接续活动。聊天、文件处理和语音是它与外部交互的具体能力，也是观察这种持续性的场景。

依据[阶段二](docs/reference/stage-2.md)与[阶段三](docs/reference/stage-3.md)，M-Agent 将持续运行与有限责任活动分开组织：

- **中枢与子系统持续运作**：接纳信息、推进记忆录入与自动浮现，按节奏形成现时主体态 PSS；责任主体未运行时，这些流程仍可推进。
- **独立工作空间承载跨次连续性**：保留信息、理解、证据、未决问题及活动安排，为后续运行提供上下文。
- **责任主体按需开展有限活动**：理解变化、调节关注、形成或调整活动，并根据真实执行结果继续承担。活动包括外部行动，也包括理解、回忆和推演；目标可以逐渐形成，沉默也是合法结果。

当前 v0 已验证的是**同一进程内、跨多次有限主体运行的连续性**：推理适配器可以替换，已有工作空间和活动关系仍可接续。持续性由中枢、子系统、工作空间与责任主体共同承载，模型按需调用。进程重启恢复和长期稳定运行仍需进一步实现与验证。

## 当前工程实现

已实现控制中枢、独立工作空间和责任主体，接通文字、时间查询、语音和本地 RAG。包括类别自动录入与浮现、独立 PSS 采样、可靠收件、结果预留、关注、稳定动作、版本提交、运行凭据与有界接续。首版采用单进程、单事件循环、有界内存、单跳类别关系，同一时刻只有一个有效主体运行。

真实对话前端连接上述架构：责任主体使用 DeepSeek 推理适配器，记忆使用阿里云 embedding，并接入正式文字回复、文件工作和真实语音。主页面提供交互入口，独立监视窗口展示理解与活动、事务接续、记忆流转、PSS 和执行证据。完整聊天场景已通过 46 项真实检查，结果见[聊天前端验收报告](docs/validation/chat-frontend-validation-report.md)；原文件交付结果见[原真实验收报告](docs/validation/real-v0-validation-report.md)。

## 真实对话前端

在项目目录执行，浏览器打开 `http://127.0.0.1:8765`：

```powershell
$python = 'F:\ProgramData\miniconda3\python.exe'
& $python scripts/run_real_demo.py --output artifacts/workspace-live
```

凭据放在本地 `.env`（已忽略提交），字段模板为 [.env.example](.env.example)。当前配置为 `deepseek-v4-pro` 和 `text-embedding-v4`，只从 Python 服务端读取。没有凭据时启动会明确失败，不退回模拟器。

直接输入问题即可收到正式助手消息。通过“＋”上传 UTF-8 `.txt`、`.md`、`.csv`、`.json` 文件（每个最多 512 KiB），说明读取、检查、去重、合并或修订要求；实际交付文件可预览、下载，修订保留原件。普通聊天不必创建事务。点击“运行监视器”打开独立窗口，查看同一工作空间的实时内部状态；停止服务用 `Ctrl+C`。

真实语音首次安装（下载 GitHub 官方模型约 156 MiB，依赖隔离到 `.venv-voice`）：

```powershell
& $python scripts/setup_voice.py
```

页面麦克风按钮录制最多 45 秒音频，经本地 SenseVoice 识别后回填输入框，检查文字再发送。助手消息旁的朗读按钮经 [edge-tts](https://github.com/rany2/edge-tts) 调用在线 Edge 语音服务，实际生成音频供浏览器播放；朗读文字会发送给该服务。识别使用 [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx)，音频在本机处理。没有依赖、模型或网络时明确显示未就绪/失败，不退回模拟语音。细节见[语音说明](docs/implementation/voice-v0.md)。

完整聊天验收经过真实模型、embedding、文件处理和语音。先在另一个 PowerShell 窗口启动全新实例，再执行客户端；每次换新的输出目录，不复用已有对话状态。自动验收会产生真实 API 用量：

```powershell
# 窗口一：从项目目录启动，保留此窗口
& 'F:\ProgramData\miniconda3\python.exe' scripts/run_real_demo.py --port 8772 --output artifacts/chat-recheck/files

# 窗口二：执行全部 46 项检查，结果和下载的文件/音频落盘
& 'F:\ProgramData\miniconda3\python.exe' scripts/validate_chat_frontend.py --url http://127.0.0.1:8772 --output artifacts/chat-recheck/results --voice
```

该场景包含普通问答、不创建事务的沉默归档、真实 CSV 检查、等待用户补充、替换推理器后延续原有两事务、同一信息影响两事务、实际去重与说明文件交付、正式回复附带两份文件，以及实际语音回环。步骤及逐项要求见[场景说明](docs/validation/chat-frontend-scenario.md)。浏览器视觉/点击与真人麦克风、扬声器尚未实测，不能由 HTTP 或音频回环结果替代。

前端边界函数检查可运行 `node scripts/check_frontend_edges.cjs`（8项，不需要实际设备或API）；这也是单独的函数验证，不冒充浏览器验收。

也保留 API 单独探测和原三段文档场景：

```powershell
& $python scripts/probe_real_apis.py
& $python scripts/validate_real_v0.py
```

原场景是“发布会筹备”：先内部理解并等待，随后同一条确认影响两项事务，跨次接续后生成一份简报。该脚本保留原文档交付策略，聊天前端采用通用对话策略。运行说明见[真实运行实现](docs/implementation/real-runtime-v0.md)，检查内容见[综合场景](docs/validation/real-scenario-v0.md)。生成筹备文稿不等于现实筹备完成，生成邀请不等于发送邀请。工作空间与消息跨主体运行保留，进程重启会清空；文件工作仓库保留实际文件及版本元数据。

## 目录

- `src/m_agent/`：新系统源码。
- `tests/`：新系统测试。
- `docs/`：本次重建的设计与实现记录。
- `config/`：新系统配置示例。
- `examples/`：完整运行与独立子系统演示。
- `scripts/validate_v0.py`：完整回归和 S1—S9 自动化验收入口。

## 工程设计

文档入口见 [工程文档](docs/README.md)。三份 v0 共同作为基线；实际代码、配置和替换接口见[运行实现说明](docs/implementation/runtime-v0.md)，逐场景结果见[验收报告](docs/validation/v0-validation-report.md)。

## 使用

需要 Python 3.10 或以上版本。核心运行时只使用标准库，真实语音使用独立可选依赖。在项目目录执行：

```powershell
$python = 'F:\ProgramData\miniconda3\python.exe'
$env:PYTHONPATH = 'src'
& $python -m m_agent demo
& $python scripts/validate_v0.py
& $python scripts/validate_v0.py --scenarios-only
```

完整演示经过真实中枢、工作空间、主体运行器及公开服务：准备历史材料 → 接纳文字 → 自动记忆处理 → 主体查询时间/RAG → 模拟播放 → 主体依据执行证据提交事务判断。JSON 输出包含动作、效果、运行轨迹与停止结果。也可运行 `examples/runtime_demo.py`。

这个离线 `demo` 的默认推理器是针对示例输入的确定性脚本，语音模拟器不发声。真实模式由上方独立入口启动，已另行验证指定综合场景的 LLM、embedding 与文件效果；这不代表通用模型理解质量或真实语音设备已验证。

验收输出 `artifacts/validation/results.json`、UTF-8 `tests.log` 和逐场景 `scenarios/*.json`。失败、跳过或预期失败均不计为通过，并返回非零退出码。原入口 `python -m m_agent` 仍只列出能力，`examples/subsystems_demo.py` 保留独立子系统演示；普通回归可运行 `python -m unittest discover -s tests -v`。

## 安装与配置

开发安装使用 `python -m pip install -e .`。本次另验证了离线 wheel 和干净虚拟环境安装，构建解释器需已有 setuptools >=68：

```powershell
& $python -m pip wheel --no-cache-dir --no-index --no-deps --no-build-isolation --wheel-dir artifacts/wheels .
& $python -m venv .venv-v0
& .\.venv-v0\Scripts\python.exe -m pip install --no-cache-dir --no-index --no-deps .\artifacts\wheels\m_agent-0.4.0.dev0-py3-none-any.whl
& .\.venv-v0\Scripts\python.exe -I -m m_agent demo
```

也可运行 `& $python scripts/check_installation_v0.py`，自动执行以上安装、隔离导入与演示检查并保存日志。

`bootstrap.build_center(reasoning_adapter=..., speech_adapter=..., clock=..., workspace=..., config=...)` 提供组装与替换接口。`with_subject=False` 可只运行自动处理。配置示例见 [config/v0.py](config/v0.py)，在同一事件循环中使用 `await center.start()`、`center.gateway` 及 `await center.stop()`，并检查停止结果。

| 已注册实例 | 当前实现 |
| --- | --- |
| `perception.user_text` | 文字接纳、请求去重、输入报告 |
| `execution.time` | 直接查询时间，默认 UTC |
| `execution.speech` | 仅离线机制演示注册，使用可取消的无声模拟器；真实前端使用下面的 `execution.voice` |
| `memory.rag` | 离线模式使用词项检索；真实模式使用阿里云 embedding 向量余弦检索，保留独立录入/检索和原子版本契约 |
| `execution.artifact` | 真实模式注册；后台写入受控目录，保存真实文件、字节数、哈希及取消/执行效果 |
| `execution.text` | 真实模式注册；保存正式助手消息，稳定请求去重，客户端接收与用户已读分开表达 |
| `execution.files` | 真实模式注册；受限上传、分页读取、CSV 检查/去重、合并及保留原件的文件修订 |
| `execution.voice` | 真实模式注册；Edge TTS 实际音频合成、SenseVoice 本地识别，所属进程执行与取消证据 |

接口见[协议与注册实现说明](docs/implementation/subsystem-registry-v0.md)，实际命令及决定见[进度记录](docs/implementation/v0-progress.md)。工作空间跨主体运行保留，进程重启会丢失；容量达到上限时拒绝新工作并继续承担已有结果责任。持久化恢复、热插拔、多主体并发和长期归档尚未实现。

旧源码、前端、数据和本地配置已备份到项目外。Git 历史保留在原仓库中；后续按需要取回独立工具能力和前端代码。
