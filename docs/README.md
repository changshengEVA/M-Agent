# 工程文档

M-Agent 的核心是“主体智能持续存在”。这里收录围绕这一研究目标的设计与实现记录：由中枢与子系统持续运行、独立工作空间承载上下文、责任主体开展有限活动，共同支持理解与活动的跨次接续。当前已接通这些运行机制，实际范围与证据见[验收报告](validation/v0-validation-report.md)。

## 当前实现

- [可用对话与独立监视窗口](implementation/chat-frontend-v0.md)：正式消息通道、主界面、监视器、HTTP 边界与当前限制。
- [文件工作能力](implementation/file-work-v0.md)：实际上传、读取、检查、去重、合并和版本修订。
- [真实语音接入](implementation/voice-v0.md)及[语音验收](validation/voice-v0-validation-report.md)：GitHub 来源、锁定安装、真实音频与本地识别。
- [聊天前端综合场景](validation/chat-frontend-scenario.md)及[逐项验收报告](validation/chat-frontend-validation-report.md)：真实问答、归档、附件检查、双事务接续、两文件交付和语音回环，46 项全部通过。
- [真实 API 与前端运行](implementation/real-runtime-v0.md)：配置、真实推理/embedding/文件执行与启动。
- [真实综合场景](validation/real-scenario-v0.md)及[真实验收报告](validation/real-v0-validation-report.md)：模型决策、两事务跨次接续、真实文件效果。

- [v0 运行实现](implementation/runtime-v0.md)：组装、职责、配置、时钟、容量、替换接口与验证边界。
- [工程进度](implementation/v0-progress.md)：实际命令、修复及交付记录。
- [子系统协议与注册机制：首版实现](implementation/subsystem-registry-v0.md)：代码职责、已注册能力、启动与调用示例、默认限制及验证边界。

## 三份工程方案 v0

| 方案 | 描述内容 | 实现状态 |
| --- | --- | --- |
| [异步子系统](architecture/subsystem-protocol-v0.md) | 三类注册协议、公共生命周期、调用与报告契约、四个初始模块的状态维护及代码组织 | 协议及独立模块已实现；追加真实向量检索、正式文字回复、文件工作、真实语音合成与识别 |
| [控制中枢](architecture/control-center-v0.md) | 自动信息处理、类别展开、录入与浮现、独立 PSS、可靠交付、能力路由与调度 | 已实现并纳入回归与场景验收 |
| [责任主体](architecture/responsibility-subject-v0.md) | 工作空间、事务、有限运行、受控服务、稳定意图、提交与接续 | 已实现；脚本化机制与真实模型综合场景分别验收 |

[初步工程架构模型](architecture/initial-engineering-model.md)保留为总体导读。三份 v0 分别维护所属模块的具体契约；[整体闭合复核](architecture/responsibility-subject-v0.md#10-三份-v0-的闭合复核)保留在责任主体文档末尾，场景验证另设独立文件。

控制中枢按[完整实现范围](architecture/control-center-v0.md#13-完整实现范围与代码组织)实现，不沿用 M1—M4 计划。PSS 按节奏采样，不等待信息流收敛。基线保留开工前设计复核的历史说明，实际运行结论由验收报告记录。

## 整体验证

[整体系统场景验证方案 v0](validation/integrated-scenarios-v0.md)包含九个场景，逐个说明核心能力、环境设置、执行步骤和通过标准，覆盖自动信息流与非收敛采样、事务接续、中断恢复、取消与目标判断、关注调整、可靠交付、多事务等待、版本冲突和停止收尾。

该文统一规定可控时钟、脚本化推理器、故障注入与取证方法。S1—S9 及变体已落实为自动测试，可用 `python scripts/validate_v0.py` 复现，逐项结果见验收报告。

## 研究依据

以下是本次重建使用的研究记录原文快照，保存于 2026-09-11：

- [阶段一：主体智能如何存在](reference/stage-1.md)：研究动机与最初的三层模型。
- [阶段二：主体连续性存在机制](reference/stage-2.md)：控制中枢、连续性内核、PSS 与有限责任活动。
- [阶段三：责任主体的运行机制与工作区记忆](reference/stage-3.md)：责任主体的功能及其与子系统、工作空间的职责边界。

阶段二、三构成当前工程设计的主要依据。阶段一用于理解研究动机，其中的三层结构不作为本次重建的模块约束。

工程文档中的接口、对象名称和技术选择属于初步建议；研究记录已经明确的职责边界与这些建议分别表述，避免把实现假设当成研究结论。
