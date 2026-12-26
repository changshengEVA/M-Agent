# M-Agent

M-Agent 是一个探索**去中心化主体认知运行时**的开源项目：以持续运转的**无意识基础设施容器**（统一物理时间 `Δt`、自然衰减暂存、PSS 只读切片与全局广播总线）承载**平权异步子系统集群**，并将**当代 LLM 置于舞台内部作为独立意识流模块**——让有条件但日常近乎连续的意识流、流式中断无缝融合、自然衰减遗忘与静夜内生思绪从底层机制中自然涌现。

> 历史 `v0` 实现（中心化责任主体、独立工作空间与真实对话/文件/语音前端）已存档于标签 `v0.4-subject-runtime`。当前仓库处于 **阶段 4（v1.1）** 去中心化重构阶段，聚焦轻量文档基准与极简异步原型验证。

![M-Agent 阶段 4：去中心化系统架构流程图](docs/assets/m-agent-architecture-v1.1.jpg)

## 核心理念

- **无意识容器中的意识流**：撤掉“舞台之上的总导演”与顶层 LLM 编排器假设；当代 LLM 真正缺失的不是推理或取舍能力，而是除它之外的整套无意识基础设施。
- **有条件但处处存在的意识流**：全系统完全沉寂则无意识流；但在清醒日常里，感官、记忆、动作副本与长程倾向几乎从不静默，意识流近乎连续流淌。
- **自然衰减与中断即融合**：各子系统 `observe` 暂存随连续物理时间差 `Δt` 自然衰减，省去沉重的显式事务表；LLM 在流式生成中途接收异步广播并无缝拼接续写，内化多任务取舍与合法沉默。
- **共识骨架 + 三大开放灰盒 + 开源插拔生态**：核心文档明确区分已达成共识的骨架（彩色实线）、面向社区的平权子系统插拔契约（靛蓝虚线），以及待实验裁决的三大灰盒（灰色虚线：广播竞选阀门、`world_sync` 站位、LLM 输出分流与防空转）。

## 文档导航

### 正式架构规范

- [01 号架构规范：M-Agent 去中心化系统架构规范（v1.1）](docs/architecture/01-system-architecture.md)

### 子系统机制文档

- [子系统机制文档索引（v1 源码实测说明）](docs/subsystems/README.md)：无意识容器与六个平权子系统各自的信号参数、运转流程、实算时间线与已知局限

### 研究演进记录

- [阶段一：主体智能如何存在](docs/reference/stage-1.md)
- [阶段二：主体连续性存在机制](docs/reference/stage-2.md)
- [阶段三：责任主体的运行机制与工作区记忆](docs/reference/stage-3.md)
- [阶段四：理智（意识）是在舞台之上还是在舞台之中？](docs/reference/stage-4.md)

## 当前进展与快速启动（v1.0）

第一版 Python 运行时内核（`src/m_agent/contracts`、`core`、`subsystems`、`adapters`）与本地 Web 实验台（`src/m_agent/lab`）已落地，**零第三方运行时依赖**（仅使用 Python 3.10+ 标准库），并通过 6 条机制不变量测试与 Python↔JS 镜像数值一致性校验。

### 启动本地 Web 实验台

```bash
# 默认模式：占位模板意识流 + 自动选择记忆后端（若 .env 配齐 Embedding 则启用向量检索，否则降级关键词记忆）
python scripts/lab.py lab

# 使用 .env 中的真实 LLM 流式接口（及 Embedding 向量检索）
python scripts/lab.py lab --backend llm

# 强制离线关键词记忆
python scripts/lab.py lab --backend template --memory keyword
```

启动后在浏览器打开 `http://127.0.0.1:8765`。实验台支持：
- **实时 / 回看双模**：顶部倍速与「跳至下一越线点」控制内核 `RealTimeAsyncClock`；底部时间轴与心智长卷可自由拖动回看（纯前端镜像按 `trace` 求值）。
- **实时可视化**：2D 移动聚光灯舞台（各子系统节点标注实时 `U / P`）、动态子系统 `U/P` 柱状图与 `Θ构成` 堆叠柱、近 30s 滚动曲线。
- **自由铺设环境轨道**：内置「问路打断」与「静夜长程倾向唤醒」轨道，也支持在「环境轨道」标签页输入对话、临时意图（可选线索）、长期关切、记忆种子及自定义轨道 JSON，或导出 `trace.jsonl`。

### 存档环境（多档位隔离）

类似 conda 虚拟环境，各档位独立存储记忆、归档、会话日志与自定义轨道于 `data/envs/<name>/`（全局 Gmail OAuth 凭证继续共享 `data/gmail/`）。**日常桌面聊天（`chat`）默认使用激活档位（初始 `main`，不注入实验台演示关切），实验台（`lab`）默认使用 `lab` 沙盒档**，互不污染：

```bash
# 查看所有档位（首次运行会自动将旧版 data/memory 与 data/sessions 迁移至 legacy 档）
python scripts/lab.py env list

# 创建空白档 / 基于现有档克隆
python scripts/lab.py env create work
python scripts/lab.py env create exp1 --clone main

# 切换 chat 默认激活档位，或临时用 -n 指定某档运行
python scripts/lab.py env activate work
python scripts/chat.py -n work
python scripts/lab.py lab -n exp1 --backend llm

# 清空 / 删除档位
python scripts/lab.py env reset lab
python scripts/lab.py env remove exp1

# 查看 / 设置 / 清空某档独立人格提示词（data/envs/<name>/persona.md，克隆时一并复制，重置时保留）
python scripts/lab.py env persona main
python scripts/lab.py env persona main --set "温和克制、像熟人聊天，说话简洁自然。"
python scripts/lab.py env persona main --file path/to/persona.md
python scripts/lab.py env persona main --clear
```

### `.env` 配置说明

参考 [.env.example](.env.example) 在仓库根目录创建 `.env`（已被 `.gitignore` 忽略），填入 OpenAI 兼容接口信息：
- `M_AGENT_LLM_BASE_URL` / `M_AGENT_LLM_MODEL` / `M_AGENT_LLM_API_KEY` / `M_AGENT_LLM_TIMEOUT`
- `M_AGENT_EMBED_BASE_URL` / `M_AGENT_EMBED_MODEL` / `M_AGENT_EMBED_API_KEY` / `M_AGENT_EMBED_DIMENSIONS` / `M_AGENT_EMBED_TIMEOUT`

> **说明**：默认 `template` 意识流后端为确定性**占位模板**（未接入真实 LLM），用于无网环境下的动力学验证与可复现实验；实验台前端引入了 Tailwind CDN 脚本，纯离线环境下页面基础样式仍可用但 Tailwind 布局类需要联网加载。

### 运行测试与校验

```bash
python -m pytest -q
node tests/js/test_mirror.js
python scripts/lab_smoke.py
python -m compileall -q src
```

## 许可

MIT，见 [LICENSE](LICENSE)。
