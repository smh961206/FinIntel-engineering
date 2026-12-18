# M1-03 · 合成 ASR 发布后补投校对

2026-12-17。依据 [BR-09、AT-004](../../product/PRD.md)、[UI-008](../../design/ui-ux.md)、[录制契约](../../architecture/capture-media.md)、[ADR-054 提案](../../adr/ADR-054.md) 与[离线校对](correction.md)。限内部回放，正式自动编排待审核。

## 匹配与发布

[扫描入口](../../../backend/src/finintel/transcription/schedule.py)接收显式指定的 CorrectionSample 元组。每轮最多检查 32 个样本，每个分片最多选择一个匹配样本。样本需包含场次、已发布的分片、原稿版本、锚点、可选校对基线、任务代码与离线输出。没有样本时不生成任务。

扫描核对未归档且未合并的直播内容、合成录制、音频登记、原始引用、当前文档版本和成功的 Fake ASR 任务。只有输出指向该分片且证据一致时才通过现有 Task 和 Outbox 投递。相同输入重复投递沿用业务幂等键。样本失配跳过，意外异常按分片隔离，仅记录分片标识和异常类型。

扫描与建任务分开执行。校对处理器在运行前检查原稿与版本，发布时锁定分片和文档后再次核验。原稿变更或人工校对发生在扫描后时，任务可能已经创建，过期结果不得覆盖当前稿。未开放真实模型、实体提取或按原文自动合成校对样本。

## 验证与回退

在 backend 目录对 src/finintel/transcription/schedule.py 和 tests/integration/test_correction_schedule.py 运行 `.venv/bin/ruff check`、`.venv/bin/ruff format --check` 和 `.venv/bin/mypy`，均退出 0。`.venv/bin/pytest -q tests/test_correction_inputs.py --tb=short` 退出 0，2 项回归通过。[临时 PG17 测试](../../../backend/tests/integration/test_correction_schedule.py)覆盖合成原稿发布、错误场次与原稿拒绝、并发补投、校对发布和过期基线。命令与结果见[并行记录](../M1-parallel.md)。

无新增迁移或公开 API。回退时先停止注入样本，核查已投递校对任务和在途尝试，再撤下维护扫描入口，保留原始证据和已发布版本。未做长时间、多进程压力验证。
