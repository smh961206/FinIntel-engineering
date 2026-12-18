# M1-04 · 合成部分报告回溯至音频分片

2026-12-17。承接[离线文本索引](index.md)，补充 [AT-005](../../product/PRD.md) 的局部证据。沿用 [ADR-054 提案](../../adr/ADR-054.md) 和[数据库版本与锚点契约](../../architecture/database/design.md)。未启用公开 API 或混合检索。

## 只读查询

在 backend 目录配置临时测试库 FININTEL_DATABASE_URL，运行 `.venv/bin/python -m finintel.entrypoints.trace_report SESSION_UUID --limit 10`，将 SESSION_UUID 替换为合成场次标识，从标准输入提供一行查询词。查询长度 1 至 64 字符，结果上限 1 至 50。退出码 0 表示命中，1 表示无匹配，2 表示参数错误或报告不可用。

[查询实现](../../../backend/src/finintel/timeline/report_trace.py)在 PostgreSQL 可重复读、只读事务中核对当前报告、发布任务、原始证据、校对版本和最新覆盖清单。重算确定性摘录与分块，原始版本须为报告实际输入。若内容已归档或合并、快照已过期、索引缺块或引用不符，拒绝返回结果。未回退到旧版。

按索引相同的分词规则，以 PostgreSQL simple 全文查询要求全部词元在同一摘录块出现，按分块顺序返回。包含摘录标题，排除无锚点的覆盖率、局限等说明。此匹配不保证连续短语。结果包含场次、版本、分块序号、原文锚点、原稿版本、录制运行和音频分片标识、序号、毫秒区间及精度。校对稿命中可以回到对应原稿，无法保证原稿逐字包含查询词。时间按分片展示，不能作为逐字时间或独立录像文件内的偏移。
## 媒体可用性

补充 [UI-006](../../design/ui-ux.md) 的离线检查。设置 FININTEL_MEDIA_DIR 为受控媒体根目录的绝对路径，可在数据库事务结束后由[音频检查器](../../../backend/src/finintel/timeline/trace_audio.py)逐项核对文件。按摘要推导封存文件名，逐级打开目录并拒绝符号链接。所有状态均保留文字引用，命令退出码仍按报告命中判定。输出不包含媒体路径、摘要或转写正文。

| audio_status | 含义 |
| --- | --- |
| VERIFIED | 核对时为规范 PCM16 WAV，大小、采样数、摘要及区间一致 |
| NOT_CHECKED | 未配置媒体根目录，仅检查登记 |
| MISSING | 已登记缺失，或找不到文件 |
| EXPIRED | 已过显式到期时间，无锁定和活动保护 |
| RELEASED | 已释放、删除中或已删除 |
| CORRUPT | 登记参数、格式、大小、摘要或时间不符 |
| UNSAFE | 文件名不符合封存规范、链接或非常规文件 |
| UNAVAILABLE | 隔离、权限不足、核查期间变化等情况 |

video_mapping 按[同场登记区间](../M1-02/mapping.md)独立评估候选录像，缺录像不影响音频核查。音频与录像都可能在检查后发生变化。此命令不授予播放权限，不清理、续期或复原媒体。

## 验证与回退

在 backend 目录对 src/finintel/timeline/report_trace.py、src/finintel/timeline/trace_audio.py 和 tests/integration/test_report_trace.py 执行 `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy`，三项退出 0。[临时 PG 测试](../../../backend/tests/integration/test_report_trace.py)覆盖缺索引、命中、无引用摘要、归档、分块引用异常、迟到缺口、缺文件、损坏、符号链接、到期、锁定和释放。实际联调结果见[并行记录](../M1-parallel.md)。

每次读取复核整场覆盖数据，未做长场次性能验证。无新增迁移。回退时撤下查询命令和只读模块，保留历史索引、任务和原始证据。
