# 对话前端与独立监视窗口

前端以“主体智能持续存在”作为项目定位。主界面提供与主体交互的入口，独立监视窗口呈现这种持续性的运行依据：信息与采样持续推进，理解、证据和活动跨次保留，责任主体按需开展有限运行。聊天和文件交付是可使用的具体能力，内部理解、等待和沉默也属于系统支持的活动结果。当前连续性范围限于同一服务进程，页面保留重启边界说明。

本轮补齐了原工作台缺少的正式文字回复通道。页面中的助手消息来自执行子系统 `message.send` 的实际结果；事务理解、目标和完成依据只在监视窗口展示，不再充当聊天回复。

## 运行与交互

```powershell
Set-Location F:\AI\M-Agent
& F:\ProgramData\miniconda3\python.exe scripts/setup_voice.py
& F:\ProgramData\miniconda3\python.exe scripts/run_real_demo.py --output artifacts/workspace-live
```

打开 http://127.0.0.1:8765 。右侧顶部或侧边栏的“运行监视器”打开独立 `/monitor` 页面，可与对话窗口并排使用。关闭网页不停止服务；停止服务用启动终端的 Ctrl+C。

主界面支持正式文字对话、最多八个文件附件、文件预览与下载、最多 45 秒录音转写、对单条助手回复的真实语音朗读。当前支持 UTF-8 TXT、Markdown、CSV、JSON，每个附件最多 512 KiB；Word、Excel、PDF、OCR 不在首版文件能力中。识别结果先进入输入框，用户检查后再发送。

语音依赖、真实模型和网络状态有明确显示。Edge TTS 朗读文字发送给在线服务；SenseVoice 识别在本机运行。缺依赖或失败不会返回模拟音频。语音来源、安装锁定与实际验证见 [voice-v0.md](voice-v0.md)。

## 职责与记录

- `perception.user_text` 保留用户实际输入及原始输入 ID；附件元数据由服务端按真实文件记录附加，模型通过文件能力读取正文。
- `execution.text` 保存正式助手消息。责任主体先保存活动，再准备稳定动作和结果容量，通过中枢调用 `message.send`。普通回复可以完全没有事务。
- 消息账本独立于单次主体运行与浏览器，最多 256 条、1 MiB。满额明确拒绝新消息，不偷偷丢弃旧消息破坏去重。相同输入 ID 和内容保留同一接纳结果，改变内容则冲突。
- `message.send` 成功只表示助手消息保存到输出账本。前端渲染后通过 `/api/messages/ack` 确认客户端收到；记录 `client_received`，不写成“用户已读”。原执行报告保持不变。
- `execution.files` 负责实际文件、不可变身份及版本，见 [file-work-v0.md](file-work-v0.md)。原 `artifact.publish` 保留，新增 `artifact.read` 可分页读回原 Markdown 交付并复核实际哈希。
- `execution.voice` 拥有所属语音进程与实际停止状态。浏览器朗读、识别请求经 `gateway.invoke` 的宿主路径登记请求意图、预留和可靠结果。主体自主调用仍须保存动作后派发。识别报告不是用户确认的指令，不自动提交对话。
- 事务目标必须明确限定交付范围：完成名单或会务文档，不等于现实会务已经完成。

## 变化帧与事务推进监视器

独立 `/monitor` 页面只保留两个主要区域：上方的 PSS 变化事件轴，以及下方按事务分行的推进图。数据来自 `/api/state` 的 `monitor.schema_version = 2`，由运行时在真实采样发布和事务成功提交时记录；浏览器轮询只读取已有记录，不推测漏掉的采样或补造推进历史。具体帧内容、差异、事务状态和原始字段在对应面板内展开。

PSS 每次真实采样都与紧邻的上一次采样比较，完全未变化的采样不占事件轴节点。初始帧作为独立基准入口；后续变化帧按事件序号等间距排列，帧号可以跳跃，间距不表示时间。点击节点可查看该帧完整内容、相较上一采样的新增／修改／移除内容，以及有明确记录的事务关联。

变化量使用“变化内容项数 ÷ 前后采样内容项身份并集数 × 100%”。默认阈值为 10%，严格大于阈值使用实心菱形，其他有变化的帧使用空心圆；正好等于阈值仍是圆形。比较按内容项身份进行，忽略纯采样时间、版本和来源轮询耗时等观测元数据；来源 `fresh`／`cached` 统一视为可用，不会仅因轮询轮转制造变化。来源过期、失败和不可用仍属于内容变化。阈值只决定监视器节点形状，不改变主体调度、可靠收件或工作空间，也不意味着“过阈值一定创建事务”。

事务推进图的横坐标是一格固定宽度的推进步，纵坐标一行一个事务。一次真实成功的 `save_workspace` 或运行提交中，若有事务写入或关联该事务的活动／证据提交，记录一个推进步；失败提交和不涉及事务的检查点不占格。同一次成功提交可影响多个事务，在同一列多行绘制线段。连续推进同一事务时线段相接，只保留每段右端点，不增加左端点。

线段中间悬浮或点击展示依据帧、本次动作和事务创建／推进信息；右端点展示该步完成后的事务理解、版本、目标、未决事项与达成依据。右端点使用提交时保存的不可变 `after` 状态，后来的事务更新不会改写旧端点。点击后还可比较提交前后的状态；最右列独立展示事务最新状态，不用最新状态冒充历史进度，也不推算没有依据的百分比。

帧与事务的关联按已登记的依据引用查找：`basis_frame_ids` 表示本次主体运行首次读取、且包含对应依据的帧；运行触发信息所在帧与本次最近读取的 `read_frame_id` 分别展示。重复读取不把旧依据移到新帧，后台生产的新帧也不会自动变成主体已读取的帧。这些引用说明信息来源，不宣称帧直接造成某次决定；缺少明确依据时显示没有关联记录。点击上方帧高亮相关推进，点击推进可回看对应帧。

记录以事件序号和推进序号保留，不为每个时间刻度分配记录。默认最多保留 128 个帧事件（初始基准也占记录窗口）、256 次推进，以及 16 MiB 紧凑 UTF-8 JSON 编码数据；字节上限计入保留帧、推进记录与上一采样比较摘要，不等同于 Python 进程内存上限。离开事件轴、但仍被推进引用的帧可继续作为关联帧保留。清理以完整事件或完整推进为单位，再清除无人引用的帧；必要时清理关联推进整组，避免留下用当前帧替代历史帧的记录。单帧超额或比较摘要无法保留时明确标记缺失，后续不制造差异。页面显示窗口容量、保留数据量和历史边界。

暂停画面仍继续读取状态，不中断主体。进程重启后，暂停中的旧画面在恢复时才切换到新进程记录。仅更新静态资源可直接刷新；已启动的旧后端没有 schema 2 采样与事务记录能力，必须启动更新后的新服务进程。界面会提示缺少记录，不从旧快照补造历史。新进程拥有独立工作空间，旧服务内容不会迁入。

前端源文件为 `monitor-model.js`（纯数据投影）、`monitor-view.js`（DOM 和交互）、`monitor.css` 和 `monitor.html`。运行 `node scripts/build_monitor.cjs` 生成路由使用的 `monitor.js`；`node scripts/build_monitor.cjs --check` 检查生成文件是否同步，`node scripts/check_monitor_model.cjs` 检查变化阈值、离散推进、历史状态与帧引用语义。运行时记录器在 `src/m_agent/control/monitoring.py`。

本轮新实时服务使用 [8880 监视器](http://127.0.0.1:8880/monitor)，可按以下命令启动；原 8765 服务未重启，保留原有 4 条消息与工作空间，和新服务独立：

```powershell
& F:\ProgramData\miniconda3\python.exe scripts/run_real_demo.py --port 8880 --output artifacts/workspace-monitor-events
```

只读预览默认读取 `artifacts/monitor-events/demo-state.json`，可先录制再启动 [8879 演示监视器](http://127.0.0.1:8879/monitor)：

```powershell
& F:\ProgramData\miniconda3\python.exe scripts/record_monitor_demo.py
& F:\ProgramData\miniconda3\python.exe scripts/preview_monitor.py --port 8879 --live-url http://127.0.0.1:8880/
```

录制脚本以固定的本地示例输入，通过实际采样与工作空间服务调用生成帧和事务提交记录，覆盖连续推进、多事务同一步以及阈值两侧的变化。它不调用 LLM 或外部服务，页面明确标为本地演示并禁用运行操作，不代表真实模型任务验收。可用 `--snapshot` 选择项目内其他已保存状态文件，真实运行快照会单独标记；可选 `--live-url` 决定预览中“打开对话”的真实服务地址。本轮 8879 预览与 8880 实时服务均已启动。

浏览器交互检查可启动 `python scripts/preview_monitor.py --port 8881 --qa scripts/check_monitor_browser.js`，再打开 `http://127.0.0.1:8881/qa`。检查脚本仅在检查页内替换状态读取，结果写入 `artifacts/monitor-events/browser-8881.json`，不调用真实运行的写接口。本轮检查结束后已停止临时 8881 服务。

本轮完整 Python `unittest` 213 项、前端纯数据模型 11 项检查均通过。Chrome 在桌面内宽 1418 px 和窄窗内宽 578 px 下分别通过 14 项交互检查，包括用 `elementFromPoint` 确认最后一格右端点实际可命中、未被状态列遮挡。报告分别保留在 [桌面检查](../../artifacts/monitor-events/browser-desktop.json) 和 [窄窗检查](../../artifacts/monitor-events/browser-narrow.json)；[桌面页面](../../artifacts/monitor-events/desktop.png)、[推进详情](../../artifacts/monitor-events/step-detail.png) 和 [窄窗页面](../../artifacts/monitor-events/narrow.png) 已逐张目视核对。以上验收覆盖本次变化帧与事务推进界面，不替代真实模型任务或语音设备验收。

`RealRuntime.execution_audit` 在真实中枢事件发生时只读捕获关联动作、请求、当时预留和事务版本。保留最多 256 个事件，每次最多四个关联动作/请求和 64 个事务，截断明确标识。它不驱动执行或写入工作空间，用于核对保存、派发、收件和完成判断的顺序。

## HTTP 边界

| 路由 | 用途 |
| --- | --- |
| `GET /api/state` | 当前进程真实状态、消息、文件及有界监视数据 |
| `POST /api/input` | `text`、可选稳定 `input_id`、`session_id`、`file_ids` |
| `POST /api/messages/ack` | `message_ids`，确认客户端接收 |
| `POST /api/files` | `name`、`content_base64`、可选稳定 `upload_id` |
| `GET /api/files/{file_id}` | 实际文件下载，重新复核大小与 SHA256 |
| `GET /api/artifacts/{artifact_id}` | 原 Markdown 交付下载，复核实际证据 |
| `POST /api/voice/synthesize` | 稳定 `request_id`、实际助手 `message_id` |
| `POST /api/voice/transcribe` | 稳定 `request_id`、PCM16/单声道/16kHz WAV 的 `audio_base64`、`mime_type=audio/wav` |
| `GET /api/voice/operations/{operation_id}` | 核对原操作实际状态与结果 |
| `POST /api/voice/operations/{operation_id}/cancel` | 接纳取消；继续核对实际退出与效果 |
| `GET /api/voice/audio/{audio_id}` | 读取经验证的实际音频 |
| `POST /api/reasoner/replace` | 主体空闲时替换推理适配器，保留工作空间 |
| `POST /api/interrupt` | 撤销当前主体运行凭据，保留已有执行效果 |

服务仅绑定 `127.0.0.1`，写请求检查精确同源 Host/Origin，路由有独立请求大小限制。模型凭据只在服务端；前端与监视快照不含密钥或运行凭据。网页不加载第三方 CDN，不将模型/文件文字写入 `innerHTML`。录音由本地 AudioWorklet 采集和转换，停止采集后再提交识别。

## 当前边界

这是一个持续的单工作空间，而不是多个隔离聊天会话。浏览器刷新保留当前进程消息和事务；进程重启后消息、事务和中枢请求账本不恢复。文件工作仓库保留实际文件与版本元数据，语音目录保留实际音频并计入容量；不会在启动时清空旧文件。没有实现无限历史、并发主体或任意系统命令执行。

聊天前端早期验收时，CUA 曾返回空浏览器清单及 `Browser is not available: iab`；该轮静态语法、DOM 关联、HTTP、真实模型、文件和语音回环验证不能替代浏览器视觉／点击或真人设备效果。当前监视器的浏览器验收独立于该历史结论，见上方记录。

完整聊天与文件交付场景已通过 46/46 项真实 HTTP 检查；实际状态、调用数量、下载文件摘要、动作顺序和早期失败修订见[逐项验收报告](../validation/chat-frontend-validation-report.md)。这次通过确认的是该场景及运行边界，不保证真实模型对任意任务都作出正确决定。
