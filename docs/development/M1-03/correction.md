# M1-03 · 校对版本与 ASR 并发配额

2026-12-17。接续[持久 ASR 任务](persistence.md)，沿用 [PT-001](../../../prompts/tasks/pt-001.md)、[PT-002](../../../prompts/tasks/pt-002.md) 与 [ADR-054 提案](../../adr/ADR-054.md)。本轮限内部离线回放，AT-004 尚未正式验收。

## 校对版本

调用方使用 `await runtime.create_task(correction_draft(content_id, spec))`，明确指定分片、原稿版本、原始锚点、当前校对版本、任务代码与离线样本。首次校对省略基线。更换基线或样本会生成不同的幂等键。[处理器](../../../backend/src/finintel/transcription/correction.py)仅接受 FakeProvider，调用 AgentRuntime 校验编辑记录可重放、数字变更有依据。二次校对同时传原文和上次校对稿，证据仍引用原文。

执行前及发布时检查内容归属、分片区间、定位精度、原文、当前版本和基线来源。发布时锁定分片和文档，拒绝覆盖人工版本和迟到结果。校对正文、编辑记录、疑难词、AgentRun 引用、父版本、原稿输入、原始锚点引用、当前版本指针、`transcript.segment.corrected` 事件和任务成功同事务提交。保留原稿和原始时间区间。[时间轴](../M1-04/revision.md)通过 `TranscriptSegment.corrected_document_id` 读取当前校对稿。

## 并发准入

[配额判断](../../../backend/src/finintel/transcription/capacity.py)在认领事务中获取 PostgreSQL 事务级咨询锁，按 READ COMMITTED 读取租约仍有效的运行中 ASR 尝试。按直播场次独占的 content_id 统计场内用量。[队列配置](../../../config/runtime/queues.yaml)当前为全局 8、每场 2。满额时保留 QUEUED 和媒体保护，增加派发代次并按心跳间隔延迟写入新一代 Outbox 的可派发时间。此时不创建尝试，不消耗重试。租约到期或尝试结束即释放配额。

## 验证与回退

在 backend 下执行，静态检查范围为 `src/finintel/transcription/{correction,capacity}.py tests/test_correction_inputs.py tests/integration/test_correction.py`。

- `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy` 检查上述 4 个文件，均退出 0。
- `.venv/bin/pytest -q tests/test_correction_inputs.py tests/test_transcription.py tests/test_ai_strict_validation.py --tb=short` 退出 0，21 项通过。
- 仓库根目录 `bash scripts/test_m1_pipeline.sh` 初次校对联调有两项失败。补齐宿主登记的 segment_refs、限制单份离线样本只运行一轮后，在临时 PG 17.12 复测退出 0，10 项通过。[本轮新增的两项](../../../backend/tests/integration/test_correction.py)以全局 2、每场 1 的测试配置并发认领，检查延迟 Outbox、释放后的新代次和尝试次数，并覆盖校对初稿发布及人工改稿后的迟到结果回滚。

未执行真实供应商调用和多进程压力测试，未自动触发 PT-001/002、实体识别或人工编辑。未新增数据库迁移、公开接口或模型模板。回退前暂停派发，核查在途任务、媒体保护和费用，再同步回退处理器、注册、配额检查和调用方，保留历史版本、引用及事件。
