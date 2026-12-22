# M-Agent

M-Agent 研究一种为 Agent 设计的、与世界同步的预期模型：各异步子系统持续运行，PSS（现时主体态）按随专注变化的节拍对它们同步采样，形成舞台的整体切片；世界同步模型以每一帧为输入持续形成预期，从与预期不符之处选出聚焦内容并广播给所有子系统，同时从每一帧中自我训练。

> 项目正在重建。此前的 v0 实现（控制中枢、独立工作空间、责任主体，以及真实对话、文件与语音前端）已存档在标签 `v0.4-subject-runtime`。

## 研究记录

- [阶段一：主体智能如何存在](docs/reference/stage-1.md)
- [阶段二：主体连续性存在机制](docs/reference/stage-2.md)
- [阶段三：责任主体的运行机制与工作区记忆](docs/reference/stage-3.md)
- [阶段四（初稿）：借助 PSS 具象化世界同步模型](docs/reference/stage-4-draft.md)
- [现象拟合记录](docs/reference/phenomena-fitting.md)

## 当前进展

理论基调已在阶段四初稿中整理，与全局工作空间理论、LIDA 的关系也已初步梳理。下一步是一个不依赖外部服务的最小演示，用来复现现象拟合记录中可以区分的现象。

## 许可

MIT，见 [LICENSE](LICENSE)。