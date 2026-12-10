# v0 工程进度

## 已核实

- 分支 `refactor/subject-runtime`；保留原有全部未提交成果，无提交/推送要求。
- Windows / PowerShell，`F:\ProgramData\miniconda3\python.exe` 为 Python 3.13.2。
- 未发现适用的 AGENTS.md；已阅读指定的七份工程与验收文档。
- 基线：`& F:\ProgramData\miniconda3\python.exe -m unittest discover -s tests -v`，25 项通过。

## 实现顺序与决定

1. 工作空间原子存储与共享契约；中枢生命周期、独立采样、可靠接入及类别流转。
2. 有界主体、受控服务及调度接续，与工作空间/网关集成。
3. S1—S9 全变体，经真实运行器与公开服务自动验收；修复后完整回归、安装和演示。

采用单进程同事件循环、有界内存与标准库；时钟等待统一支持可推进单调时间。
工作空间、主体、验收测试并行实现，中枢与最终集成由主任务负责。设计职责不改变。

## 已完成

- 中枢全部职责已接通：生命周期、独立 PSS、可靠收件/确认、按成员展开的录入与自动浮现、统一网关、关注规则及主体调度。
- 独立工作空间已实现：原子预留/收件、事务与证据、活动、动作、检查点、版本提交、命令审计、有界固定视图、运行凭据及跨次接续。
- 主体已实现：有界上下文、结构化提案校验、有限推理循环、受控服务、可替换 ReasoningAdapter。
- `build_center()`、`python -m m_agent demo`、配置示例、统一验收与离线安装验证脚本已交付，原入口和子系统示例保留。
- S1—S9 全部 31 个场景变体经真实运行边界执行；最终完整回归 107 项全通过，0 跳过/未通过。
- README、三份基线状态注记、运行说明、容量说明与逐项验收报告已更新。首版必需项无剩余待办。

## 关键修复与约定

- 修复首轮整体验证发现的来源确认类型与停止参数位置错误；首次失败后未减少场景，完成后复验。
- 修复成功确认被重复查询重新重试、拒绝后同请求重试缺少预留、直接调用不同等待者预算耦合等交接问题。
- 元数据与未来结果均有实际预留；超长原因/状态更新原子拒绝，不占用已有结果位置。
- 修复上下文元数据挤占触发正文、读取预算双扣、工作空间与中枢时钟不一致、未收件报告从审计读出口泄漏。
- 继续条件使用宿主单调秒数；关注 UTC 期限在登记时换算。条件先到复查、一次消费、延后项重新分配、触发链预算及旧协程锁实际生效。
- 停止返回值区分等待预算到期与真正停止；最后输入继续登记和执行全部下游义务。

## 实际测试命令与结果

均在 `F:\AI\M-Agent` 用 `F:\ProgramData\miniconda3\python.exe` 执行。

| 命令/阶段 | 实际结果 |
| --- | --- |
| `-m unittest discover -s tests -v`，修改前 | 25 项通过 |
| `-m unittest discover -s tests -p test_workspace.py -v`，最终局部 | 25 项通过 |
| `-m unittest discover -s tests -p test_gateway_reservations.py -v` | 6 项通过 |
| `-m unittest discover -s tests -p 'test_subject*.py' -v` | 11 项通过 |
| `-m unittest discover -s tests -p test_control_boundaries.py -v` | 9 项通过 |
| `scripts/validate_v0.py`，最终完整回归 | **107 项通过，31 场景，0 未通过** |
| `scripts/validate_v0.py --scenarios-only --output artifacts/validation-scenarios` | **31/31 通过** |
| `scripts/check_installation_v0.py` | 离线 wheel、虚拟环境安装、pip check、隔离导入、能力清单、安装后的完整 demo 全通过 |
| `-m compileall -q src tests scripts examples config` | 退出码 0 |
| `examples/subsystems_demo.py` | 原独立子系统演示退出码 0 |

首次 wheel 构建因默认 pip 缓存目录写权限失败，改用 `--no-cache-dir` 在授权范围内完成；未提升权限或请求外部操作授权。

逐项最终结果与运行代码摘要见 `artifacts/validation/results.json`；场景原始证据见同目录 `scenarios/`。安装命令、日志、wheel 摘要和实际模拟效果见 `artifacts/installation/results.json`。统一解释见 [v0-validation-report.md](../validation/v0-validation-report.md)。

## 外部能力边界

真实模型理解质量、真实语音设备、语义嵌入质量未运行；默认 demo 是固定输入策略及无声模拟器。持久化、热插拔、多主体并发、长期归档不在本版范围。未对这些能力宣称通过；没有首版机制验收阻塞。

## 真实 API 与前端追加任务（2026-09-12，进行中）

- 核实分支仍为 refactor/subject-runtime，保留全部未提交成果；追加前回归 107/107。
- 仅从用户指定备份 `.env` 迁移 DeepSeek 与阿里云 embedding 必需字段至本地 gitignored `.env`。不输出凭据，不迁移其他服务。
- `scripts/probe_real_apis.py` 真实调用通过：DeepSeek `deepseek-chat` JSON 返回、阿里云 `text-embedding-v4` 1024 维向量。证据 `artifacts/real-validation/api-probe.json`。首次沙箱调用受 WinError 10013 限制，在获准联网执行后通过。
- 新增真实 HTTPS 客户端、严格 JSON 推理适配器、向量记忆子系统及后台 Markdown 文件交付。原脚本化/无声模拟 demo 保留作机制回归，真实模式不注册语音模拟器。
- 综合场景：资料在主体停用期间自动录入/浮现；两项等待事务先内部理解；换新推理适配器，统一新信息更新两项事务并实际生成一份合并文件。正在经真实 API 实测，尚未宣布通过；通过后制作连接真实系统的前端。
- 当前验证入口 `scripts/validate_real_v0.py`，按真实状态谓词等待并保存阶段快照、决策与文件哈希，不写入预期成功状态。
- 真实 attempt-01 暴露新快照将方法当属性的组装错误，已修复；attempt-02 等待事务超时，18次模型提案被严格JSON边界拒绝，没有伪造事务/文件成功。失败证据保留 `artifacts/real-validation/attempt-02/`。
- 修复主体每步仅有最新反馈导致前几步真实动作ID/版本丢失：新增有界 service_history（32条/32KiB存储，投影纳入同一上下文预算），无语义替代。补HTTP取消后的并发槽持有及模型响应/配置安全校验。回归158/158。
- HTTP后端已实现并真实启动读取中心状态，尚未写前端。正在修正真实模型wire提示并收紧场景的来源、预留、时序及文件证据断言。
- 真实 attempt-03 保留原始响应，确认flash多层JSON漏括号；没有补括号后冒充模型正确。提示补合法嵌套示例，改用同一DeepSeek实际列出的deepseek-v4-pro，API探测通过。
- 真实 attempt-04 完整通过 **29/29检查，71.60秒**：主体停用时两自动流转、归档内部理解无事务、两等待事务、新适配器跨次延续、同信息影响两事务、真实历史向量来源、唯一动作/请求/派发、检查点与真实容量预留在派发前、文件实际结果后才判断完成、6条流转、干净停止。原始证据与文件 `artifacts/real-validation/attempt-04/`。
- 场景通过后开始静态前端；从全新真实中心空态启动，不用验收快照填充live页面。前端浏览器全流程验证待进行。

## 真实 API 与前端追加交付结果（2026-09-12）

- 本地 `.env` 配置 DeepSeek `deepseek-v4-pro` 与阿里云 `text-embedding-v4`（1024维），真实探测通过；凭据未进Git、模型上下文或前端。源码/文档/验证证据检查未发现密钥内容。
- 真实综合场景 attempt-04：29/29通过，71.60秒；5次主体运行，其中run-4身份冲突释放后run-5依据原文件接续，未重复派发。文件与完整证据保留。
- 实际前端 HTML/JS/CSS 已交付；输入、三段示例、独立事务与版本、内部活动、真实文件预览/全文/下载、PSS、可靠收件/确认/处理分别计数、自动记忆流转、模型调用、运行证据、推理器替换和中断均接真实HTTP边界。没有预填验收快照。
- `scripts/validate_real_web.py --url http://127.0.0.1:8765 --output artifacts/real-validation/web`：31/31真实HTTP检查通过，76.91秒。保留此运行时供用户直接查看，地址 http://127.0.0.1:8765，启动PID106516；不是历史快照回放。
- 最终HTTP等待屏障补强后，隔离安装的 `.venv-v0\Scripts\python.exe -I -m m_agent.web.server --port 8766 ...` 再跑 `--output artifacts/real-validation/installed-web`：31/31通过，62.52秒；5个run均committed，13次LLM/5次embedding，实际文件652字节。
- `scripts/validate_v0.py --output artifacts/validation-with-real`：最终160/160通过（含31场景）；`--scenarios-only --output artifacts/validation-scenarios-with-real`：31/31通过；0跳过/失败。
- `scripts/check_installation_v0.py --output artifacts/installation-with-real`：离线wheel、项目venv安装、pip check、隔离导入、旧CLI演示、真实web入口help与三份已安装静态资源全通过；安装后的真实HTTP运行另验通过。
- `node --check src/m_agent/web/static/app.js`、61个DOM ID/引用校验、`python -m compileall -q src tests scripts examples config`通过。
- 最终runtime_tree_sha256：ad5cea6cb25a08deeac08adf13e36de9740d7e974c40a895c77826cc1c68d9fe；wheel_sha256：0338f186ef058eec393adb82ce817ec452cb4735886121c38ad3bc405c624e4b。
- 浏览器视觉/点击检查受阻：CUA无浏览器或app连接，iab不可用；实际返回记录 `artifacts/real-validation/browser-check.json`。未以HTTP测试冒充浏览器验证。真实语音设备、任意任务模型质量、进程重启恢复仍未验/不在范围。
- 更新README、docs索引、真实运行/场景/推理wire说明与 `docs/validation/real-v0-validation-report.md`；保留所有早期失败与修订理由，不提交、推送或覆盖旧工作区成果。
- 最终交付只读检查：8765主demo仍running、无fault、两事务resolved/v3、一个真实630字节文件；安装验证用8766进程已按父子进程身份核对后停止（未删除文件），证据 `artifacts/real-validation/delivery-state.json`。

## 可用聊天前端、文件工作与真实语音（2026-09-12，进行中）

- 用户要求可实际使用的对话前端、文件工作子系统、GitHub 真实语音接入和独立美观监视窗口。主界面不再用内部事务字段充当助手回复。
- 分支仍为 `refactor/subject-runtime`，Python 3.13.2；保留所有已有成果和旧验证证据。修改前 `scripts/validate_v0.py --output artifacts/validation-before-chat`：160/160、31 场景变体全部通过。
- 并行实现：正式文字输出消息账本与中枢组装（主任务）、受限真实文件工作（file_work）、真实语音项目适配（voice_integration）、对话界面及独立 `/monitor` 窗口（chat_frontend）。
- 对话输出经执行子系统 `message.send`：主体先保存动作意图，再调用中枢派发；保存、客户端接收、人类阅读分开表达。不要求每句回复创建事务。
- 文件首版支持 UTF-8 txt/md/csv/json 的上传、读取、处理及新版本交付，不把未知格式解读或任意系统命令伪装成已有能力。原 Markdown 交付兼容保留。
- 真实语音拟采用 GitHub edge-tts 中文合成及 sherpa-onnx SenseVoice 本地 CPU 识别，正在安装与真实实测；录音识别后由用户检查文字再发送。未通过前不称已验证。
- 本轮再次检查浏览器连接：CUA `getState` 返回 apps=[]、browsers=[]；创建 iab 返回 `Browser is not available: iab`。浏览器视觉、真人麦克风/扬声器效果仍受环境限制，继续完成代码、HTTP、真实音频验证，不将其计为通过。
- 已完成 `message.send` 正式回复、文件工作六能力、`artifact.read` 兼容读回、真实语音两能力、七份对话/独立监视静态资源及对应 HTTP 路由。原接口与离线回归保留，真实前端不注册模拟语音。
- 新增文字回复 5 项、真实 HTTP 边界 3 项、语音网关完成后重试 1 项、文件工作 14 项、语音 11 项通过。`scripts/validate_v0.py --output artifacts/validation-chat-first`：194/194、31 场景通过；随后新增两项原 Markdown 读回测试，`test_artifact.py` 9/9 通过，最终全回归待跑。
- 真实 GitHub 语音已安装：Edge TTS 7.2.8、sherpa-onnx 1.13.8 + SenseVoice int8。实际 `scripts/validate_real_voice.py --output artifacts/voice/final-compact` 18/18 通过，6.43秒；实际 MP3 38880 字节、6.48 秒，本地 ASR 对应识别成功，执行期间 78 次 PSS。依赖/模型摘要与前期失败均保留。
- 完整聊天场景 `scripts/validate_chat_frontend.py --url http://127.0.0.1:8770 --output artifacts/chat-validation/attempt-01 --voice` 首次 **未通过**：140.27 秒，14 通过、1 失败、31 未运行。问答/归档/真实上传/去重/客户端接收通过；附件检查阶段真实模型混淆能力名与受控服务，随后反复读工作空间，无事务或检查动作。40 次 LLM / 5 次 embedding 的失败原始状态保留，不计为通过。
- 修正为通用调用层次提示：包括只读能力也必须保存活动→准备动作→调用动作；文件 ID 不用于 `read_workspace`。解析器仍严格拒绝错误命令，错误反馈补正确调用路径；诊断增加受控服务名、读类别、能力名和反馈错误代码，不输出模型正文或密钥。
- 第一次验证进程 PID119920 已确认空闲后保存状态并停止。新版验证仍用8770、全新 `artifacts/chat-live-attempt02/files`，将运行完整 attempt-02。旧8765服务及原文件保持，最终替换前会保留旧状态。下一步完成真实46项场景、修复复验、完整回归/安装、最终报告和可用启动入口。
- attempt-02 验证服务 PID127180（8770），新泛用能力调用说明生效；当前已实际经过附件检查、两等待事务、替换适配器、确认后生成 CSV 与 Markdown，最终46项结果仍等待客户端完成，不提前计通过。
- 最新 `scripts/validate_v0.py --output artifacts/validation-chat-final` **196/196、31场景全部通过**；`scripts/check_installation_v0.py --output artifacts/installation-chat` 离线wheel/隔离安装/CLI/七份静态资源通过；三个 JS 语法、compileall、diff check通过。
- 已启动隔离安装版服务8771，launcher PID121152，输出 `artifacts/chat-installed-live/files`；voice_integration 正执行扩展后的原三段发布会 HTTP 场景（原31项要求保留，追加监视页、结果预留和正式文件消息）。结果目录 `artifacts/chat-validation/installed-legacy-web`。不要与8770新46项场景混用。
- attempt-02 **未通过**：155.26秒，20/46通过，严格 `confirmation_links_both_affairs` 失败。两份真实文件、同两事务、版本、容量预留与派发/收件/完成顺序已形成；但专门 EvidenceLink 仅关联一项事务（活动记录关联了两项），最终助手回复只附 Markdown，遗漏 CSV。后续只读取证见 `attempt-02/post-failure-review/`，不替换失败结果。保留原严格关联及附件要求，没有放宽断言。
- 隔离安装后的旧发布会HTTP场景也 **未通过**：87.02秒，前30项通过，正式助手消息交付检查失败。实际1个772字节文件、同两事务达成和执行证据成立，但没有 message.send 动作。证据 `artifacts/chat-validation/installed-legacy-web/`；8771仍保留该进程待最终清理。
- 修正通用收尾规则：用户要求交付的文件必须全部进入正式回复的 file_ids，并核对消息实际成功后才处理完原输入；跨次只收到执行/记忆报告时也应补齐尚未发送的交付消息；只有成功回复已存在时才对后续自动结果沉默。同一变化影响多个事务时明确保存专门 EvidenceLink。能力/主体职责未变，模型仍真实决策，不用宿主补造回复或附件。
- 已保存并停止 attempt-02 服务 PID127180；attempt-03 在8770以 `artifacts/chat-live-attempt03/files` 全新目录运行，等待46项完整结果。之后重建最终wheel并重跑安装后旧HTTP，更新最终验收报告与196项回归摘要。当前仍不能宣布聊天交付通过。

- attempt-03 **46/46通过，168.59秒，0失败/未运行**：真实两事务均resolved/v3，正式EvidenceLink覆盖两事务，两份文件经同一助手回复全部附带，准备/版本/预留/唯一派发/实际收件在目标达成前，实际TTS→本地ASR及未确认识别稿不发送均通过。32次LLM、7次embedding，10次主体运行。详见 `docs/validation/chat-frontend-validation-report.md` 与 `artifacts/chat-validation/attempt-03/`。
- `scripts/validate_v0.py --output artifacts/validation-chat-delivery` 196/196通过；`--scenarios-only --output artifacts/validation-chat-delivery-scenarios` 31/31通过；compileall、3个JS语法、diff check通过。
- `scripts/check_installation_v0.py --output artifacts/installation-chat-delivery` 通过；最新安装版8771的原三段HTTP场景 **38/38通过，115.98秒**，23次LLM/5次embedding。实际artifact.publish→artifact.read→message.send，唯一599字节文件真实下载。原失败保留，最终通过证据 `artifacts/chat-validation/installed-legacy-web-final/`。
- 默认8765已升级为当前真实前端，全新 `artifacts/workspace-live`，PID124712；七资源200，空白真实工作空间，中枢无fault，Edge TTS及SenseVoice均ready。原PID106516停止前状态保存 `artifacts/live-demo/before-chat-upgrade-state.json`，原文件未动。完成实例8770（PID120672）保留，可看实际46项场景结果。
- 最后前端只读复核发现3项边界问题：空文字附件发送会400、空ASR结果会循环轮询、实例重启旧语音任务未清理。chat_frontend正修复app.js并增加实际函数Node检查；之后重建wheel/检查静态打包、更新最终源码摘要。后台真实38/46项结果已通过，此处前端边界不得省略。

## 当前交付状态（2026-09-12）

- 上述3项前端边界已修复。`node scripts/check_frontend_edges.cjs --output artifacts/chat-validation/frontend-edge-check.json` **8/8通过**；实际运行app.js函数，明确受控DOM/HTTP/计时边界，不冒充浏览器。app.js SHA256 `654b4182d1cace3e6f74fc284ff7e8f0244385be6ad9f1daab6914e8112d90e1`。
- 修复后 `scripts/validate_v0.py --output artifacts/validation-chat-release` **196/196、31场景通过**；`scripts/check_installation_v0.py --output artifacts/installation-chat-release` **通过**。最终63份Python/静态包文件逐字节匹配源码和隔离安装，8765与8770各七份实际HTTP资源匹配最终安装包。
- 最终 runtime_tree_sha256 `6b10833bd7152fdeface1a055aa6b3ffb76423ece7e2997dc067122a48680d2b`；wheel_sha256 `9c9878b52bcc6974d3f96ac52ecfc9a6d3e50095cc1a9ad814c2cf7f1d3c4cb5`。证据 `artifacts/workspace-live/delivery-final-check.json`。
- 对话主界面 http://127.0.0.1:8765 ，独立监视器 http://127.0.0.1:8765/monitor ，PID124712，真实空白工作空间可直接使用。真实完整场景保留 http://127.0.0.1:8770 （PID120672），7条消息、2事务、3文件；不是快照回放。8771临时安装验证进程已安全停止，保留最终状态与文件。
- 真实模型/embedding/文件聊天46项、安装版实际HTTP38项、真实语音专项18项通过；原失败全部保留，没有放宽场景或替模型补造结果。最后客户端修复不改变后端，再以函数边界、安装与真实资源核对验收。
- README、文档索引、运行/文件/语音/聊天实现说明、逐项聊天验收与v0报告已更新。152个文档本地链接检查通过；源码和文本验收记录863个文件核对未含两项配置密钥，`.env`保持gitignored（检查只记录匹配状态，不输出密钥）。
- 首版运行机制及规定场景验收完成；真实浏览器视觉/点击、真人麦克风与扬声器仍未运行，CUA无可连接浏览器，不计为通过。单进程消息/事务重启恢复、多工作空间、任意格式文件/系统命令不在当前实现范围。未提交或推送，保留已有工作区成果。

## 核心定位表述修正（2026-09-13）

- 用户指出项目核心是“主体智能持续存在”，原README和前端将它收窄为工作推进。核对阶段二、阶段三研究定义后，README首句明确核心，说明中枢/子系统持续运行、独立工作空间承载连续性、责任主体有限活动的共同作用；保留内部理解、关注调整、目标逐渐形成和合法沉默。
- 首页标题、品牌副标题和欢迎区改为“主体智能持续存在”；监视窗口改为“看见主体智能的持续存在”“理解与活动跨次保留”。同步文档索引和前端实现说明。当前v0的同进程连续性、重启恢复尚未实现等边界继续明确。
- 本次仅调整README、文档和两份HTML的文字；没有更改主体策略、调度、模型调用、交互JS或DOM身份，也没有加入持续模型推理或自动闲聊。
- 实际检查：`git diff --check`通过；`F:\ProgramData\miniconda3\python.exe -`执行HTMLParser/JS字面ID引用与本机HTTP核对，两页面无重复ID或丢失引用；8765首页和监视页均HTTP200，响应与新源码逐字节一致，刷新即可看到。证据 `artifacts/positioning-copy-20260913/results.json`。本次未重新调用付费API或将旧46/38项场景结果记作新运行；未重建此前wheel，历史版本摘要与验收记录保持原样。
- 原8770验收实例本次探测不可连接，未重启或重建历史状态。8765可用。此次没有浏览器视觉验收；文案更新不扩大既有能力验收范围。
