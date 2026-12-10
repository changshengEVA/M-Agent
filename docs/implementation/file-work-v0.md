# 文件工作能力 v0

日期：2026-09-12。实现：[file_work.py](../../src/m_agent/subsystems/execution/file_work.py)；自动验证：[test_file_work.py](../../tests/test_file_work.py)。

`execution.files` 是执行类子系统，拥有真实文件读写、运行状态和操作结果。主体决定需要怎样处理资料，中枢经统一能力入口派发和可靠收件，文件子系统只执行明确请求。它不建立事务、不直接修改工作空间，也不把生成文件解释为现实世界任务已经完成。

## 能力与实际效果

| 能力 | 模式 | 输入与行为 |
| --- | --- | --- |
| `file.list` | direct | `limit`（1—32）；返回实际登记文件，按最新优先，并说明总数与是否截断 |
| `file.read` | direct | `file_id`、`offset`、`max_chars`；先校验文件大小与 SHA-256，再分页读取 UTF-8 字符；下一页使用 `next_offset` |
| `file.inspect_csv` | direct | `file_id`、`sample_rows`；读取实际 CSV，返回列名、数据行数、全空行数、完全重复行数、空单元格数与有界样本 |
| `file.write` | background | `filename`、`content`、可选 `parent_file_id`；生成新文件，修订保留原文件，新身份记录父版本 |
| `file.merge` | background | `file_ids`、`filename`、`separator`；实际读取各文件，按顺序合并，输出记录全部来源身份 |
| `file.transform_csv` | background | `file_id`、`filename`、`deduplicate_by`、`drop_empty_rows`；按指定列保留第一条记录，默认按全部列比较，可去除全空行；报告输入、输出、移除空行和重复行的准确数量 |

CSV 去重按原始字段精确比较，不做大小写归一化，也不自动补齐缺失值。空白行判定和空单元格统计会忽略空格；包含逗号、换行的合法引号字段由标准库 `csv` 解析与重新转义。列名必须唯一且非空；每行列数必须与表头一致。最多 128 列、10,000 数据行，每个字段最多 32,768 UTF-8 字节。

所有文件操作只接受仓库签发的 `file_id`。模型不能提供本机目录、读取任意路径或启动任意命令。`artifact.publish` 保留原有 Markdown 交付行为与回归测试，文件工作子系统补充实际资料读取、修订、合并及 CSV 加工。

## 宿主上传与下载

宿主可调用：

```python
schemas = register_file_work_schemas(registry.schemas)
files = FileWorkSubsystem(repository_dir, schemas=schemas)
registry.register_execution(files)

# 生命周期由中枢正常启动后：
info = await files.store_upload("名单.csv", actual_bytes, upload_id="stable-upload-id")
actual_download = await asyncio.to_thread(files.read_bytes, info.file_id)
```

上传只存储真实用户文件，并返回不可变 `FileInfo`：`file_id`、文件名、媒体类型、实际字节数、SHA-256、来源类型、父文件身份、来源文件身份和创建时间。宿主随后通过真实文字输入通道递交含该身份的附件说明。没有读取文件前，说明中不能伪造正文或分析结论。

同一实例内，同一 `upload_id` 与相同文件名、字节内容只产生一个文件；相同身份配不同内容拒绝。HTTP 调用者中断等待不会取消已经属于子系统的写盘任务，可用原上传身份重试核对。上传不是模型动作；模型发起的读取、加工和写入仍须使用已保存动作意图与容量预留后的统一能力调用。

`FILE_ARGUMENT_TYPES` 可注入 `LLMReasoningAdapter.capability_argument_types`，解析为明确的不可变输入类型。`FileWriteValue.file` 返回实际文件身份；CSV 转换结果额外提供准确的行数变化。成功报告的 `FileEffects` 明确记录 `published`、`file_id`、`bytes_written`、`sha256`。文件成功落盘不表示浏览器已下载或用户已读。

## 容量、保存与故障语义

默认最多 256 个文件，单文件 512 KiB，仓库总内容 16 MiB。文件名最多 120 UTF-8 字节，合并最多 16 份来源。上传与后台写入在暂存前预留文件数量和字节容量；并行上传同时受子系统在途上限限制。协议请求、报告、模型上下文仍有各自的独立容量约束。`file.write` 的模型正文还受公共协议单字符串 128 KiB 限制。

文件存储在专用目录的 `file_id/content` 与 `file_id/metadata.json` 中。先写完内容和元数据并刷新磁盘，再原子改名发布完整目录；此后不覆盖内容。对外读取会核对路径、普通文件类型、大小与 SHA-256，拒绝符号链接、Windows reparse point、目录越界和多重硬链接。不会自动删除用户源文件或旧版本。

仓库在正常重启后重新读取并核验全部文件与来源关系。v0 的事务工作空间、运行记录和能力请求去重仍采用实例内内存语义，不能把文件持久保存理解为整个 Agent 已支持崩溃恢复。同一仓库只允许一个活动拥有者，当前入口不提供跨进程协调。

如果进程在暂存阶段崩溃，重启发现残留暂存目录、不完整 bundle、未知文件或内容损坏时，明确启动失败并保留现场，需要人工检查；不自动删除现场，也不声称已经恢复。正常失败与取消会清理本操作拥有的暂存文件。

取消接纳、实际结束、成功发布与事务完成分别记录。排队操作可立即取消；写盘过程中取消只登记请求，等待实际写盘返回并清理暂存后才给出 `cancelled`。已发布操作返回 `already_finished`，原文件及已发生效果保留。

## 本版支持与未实现

支持 UTF-8（含 BOM）`.txt`、`.md`、`.csv`、`.json` 的上传、下载和上述实际加工。JSON 必须合法；CSV 必须满足结构与容量边界。不支持 PDF、Word、Excel、图片解析，不提供 Office 排版、OCR、任意脚本执行或本机目录扫描。前端应如实标出支持类型，不将不支持格式默默转成占位文本。

## 自动验证

在 `F:\AI\M-Agent` 中执行：

```powershell
& 'F:\ProgramData\miniconda3\python.exe' -m unittest discover -s tests -p test_file_work.py -v
```

实际结果：14/14 通过。覆盖真实上传字节与元数据、重新启动读取、Unicode 分页、原件保留及稳定请求、真实合并来源、CSV 准确行数和缺失值、非法格式路径、内容篡改、硬链接拒绝、不完整现场保留、并发容量、排队取消、真实磁盘暂存期间的取消屏障、调用者等待中断后的核对、磁盘失败，以及真实中枢／工作空间／主体运行器下的动作意图、派发预留、可靠结果和文件读回。测试时序采用明确事件屏障，不依赖真实睡眠的偶然顺序。

这些测试验证文件机制与公开调用边界，不代表真实模型理解质量、浏览器渲染或语音设备效果。真实模型和前端的整体结果应记录在相应整体验证报告中。
