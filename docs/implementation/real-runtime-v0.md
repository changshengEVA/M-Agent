# 真实 API 与本地演示运行

真实组装位于 `m_agent.real_runtime.RealRuntime`：文字感知、时间查询、真实 embedding 记忆、真实文件交付、正式文字输出、文件工作和真实语音，共七个注册实例，连接控制中枢、独立工作空间及 `LLMReasoningAdapter`。不注册模拟语音。原 `python -m m_agent demo` 保留为可离线复现的机制演示。当前主界面和独立监视窗口见[对话前端说明](chat-frontend-v0.md)。

## 配置

项目根目录 `.env` 已在 Git 忽略范围，模板为 `.env.example`。所有密钥只由 Python 服务端读取；前端只能读取 provider/model 的公开配置。也支持同名 `M_AGENT_` 环境变量覆盖。

| 字段 | 用途 |
| --- | --- |
| `M_AGENT_LLM_BASE_URL` / `MODEL` / `API_KEY` | 对应完整字段前缀，例如 `M_AGENT_LLM_MODEL`；兼容 chat/completions 的 HTTPS 服务 |
| `M_AGENT_EMBED_BASE_URL` / `MODEL` / `API_KEY` | embedding 服务；文档批次及查询均真实请求 |
| `M_AGENT_LLM_TIMEOUT` / `M_AGENT_EMBED_TIMEOUT` | 有界调用等待秒数；超时不意味着远端已停止 |
| `M_AGENT_EMBED_DIMENSIONS` | 向量维数，当前1024；读写统一且严格校验 |

当前采用已实测可调用的 `deepseek-v4-pro` 和 `text-embedding-v4`。旧配置的 `deepseek-chat` 被服务端映射为 `deepseek-flash`，其早期完整场景提案格式连续失败，故切换到同一服务实际列出的 pro 模型并重新验证。Chat 请求使用 JSON 模式和明确的 JSON 指令；embedding 每次不超过10条。接口依据 [DeepSeek Chat API](https://api-docs.deepseek.com/api/create-chat-completion/) 和 [阿里云文本向量接口](https://www.alibabacloud.com/help/en/model-studio/text-embedding-synchronous-api)，实际响应及用量另由本地验收证据记录。

`scripts/probe_real_apis.py` 是显式真实联网探测，不在普通单元测试中运行。失败会非零退出，不自动切换提供方或落回脚本。

## 运行边界

- HTTP 使用标准库，最多4个在途请求，有限响应字节、超时和诊断环形队列。调用方取消后，后台请求继续占用槽位直至真实完成；日志明确区分调用方等待结束与远端结果。
- 文本向量记忆最多256份材料、2048个分块。新材料在全部向量成功后原子可见；查询捕获固定索引版本，不能混用更新前后的分块及向量。
- LLM 无私有聊天历史，决策由有界工作空间/PSS/工具反馈提供。JSON 解码仅产生允许的 typed command，所有副作用仍走租约、版本、预算和容量检查。
- 原 `artifact.publish` 限单个 Markdown 正文64KiB，`artifact.read` 可分页读回；新增[文件工作能力](file-work-v0.md)支持每文件512KiB的受限文本上传、读取、CSV检查/去重、合并和新版本写入。实际文件具有唯一身份、字节数和SHA256，取消不会删除已发生的文件效果。
- 一个主体运行最多240秒、24步及24次能力调用；触发链仍受8次运行上限约束。API失败、模型无进展和链预算耗尽会显式显示，不能自动显示成功。

这些限制不是多租户服务或远端公开部署承诺。演示只监听本机；工作空间在内存中，进程关闭后清空，实际发布文件保留。

## 验证入口

```powershell
$python = 'F:\ProgramData\miniconda3\python.exe'
& $python scripts/probe_real_apis.py
& $python scripts/validate_real_v0.py
& $python scripts/validate_v0.py
```

前端用 `& $python scripts/run_real_demo.py --output artifacts/workspace-live` 启动，只监听 `http://127.0.0.1:8765`。从项目根目录使用已安装包可运行 `python -I -m m_agent.web.server --env F:\AI\M-Agent\.env --output artifacts/workspace-live`。无需 Node 或前端构建步骤，HTML/JS/CSS 随 wheel 一起安装。语音依赖独立安装一次，见[真实语音说明](voice-v0.md)。

`scripts/validate_real_web.py --url http://127.0.0.1:8765 --output artifacts/real-validation/web-new` 从新的运行时真实提交三阶段输入、替换推理器、检查事务和下载文件；输出目录必须为空，运行时必须未接纳输入。它不会重置已经使用的系统。这个客户端验证 HTTP 集成，不执行浏览器 JavaScript，不冒充页面点击或视觉检查。

综合场景设计见 [真实场景](../validation/real-scenario-v0.md)。真实验收与原S1—S9机制验收分别记录，不混淆模型质量、设备质量与机制正确性。

默认前端使用通用 `CHAT_INSTRUCTIONS`，真实模型负责正式回复和全部附件交付；原直接验证脚本显式使用 `DEMO_INSTRUCTIONS` 保留文档场景策略。新增完整聊天客户端为 `scripts/validate_chat_frontend.py --url ... --output ... --voice`，46项实际检查通过及早期失败见[聊天验收报告](../validation/chat-frontend-validation-report.md)。
