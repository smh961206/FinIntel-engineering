# M1-03 · 合成校对稿交接已知实体

2026-12-17。依据 [BR-09、AT-004](../../product/PRD.md)、[UI-008](../../design/ui-ux.md)、[任务运行时](../../architecture/task-runtime.md)、[数据库契约](../../architecture/database/design.md)、[工作流](../../../config/workflows/dags.yaml) 及 [ADR-054 提案](../../adr/ADR-054.md)。限内部离线回放。

## 匹配与发布

[交接入口](../../../backend/src/finintel/transcription/entity.py)在 [合成校对](schedule.md) 完成后接收显式 EntitySample。样本包含场次、分片、原稿版本、校对版本、原始锚点和已登记实体 ID。每轮最多 32 个样本，每个校对版本最多选一个，每个样本含 1 至 32 个唯一实体。未提供样本时不派发任务。

扫描检查成功的校对和 Fake ASR 任务、合成录制、同一场次的分片、当前校对文档和原稿引用。实体必须位于 fixture 命名空间，名称出现在校对正文且目录中无同名歧义。校对稿已有关联时不追加或替换。相同输入复用已有任务，目录证据变化使旧输入失效。

通过 live_segment 工作流的 classify_entities 节点投递到 realtime_analysis 队列。发布前按既有顺序锁定分片和文档，再锁定校对版本，核对版本、输入摘要和目录。实体提及以 VersionEntity 的 mention 角色与任务成功同事务提交，不改原稿、校对正文或人工版本。[时间轴输入](../../../backend/src/finintel/timeline/revision.py)随即可以读取该版本的实体及摘要。此处仅验证已知实体引用，未做 PT-007 消歧、别名匹配、线上目录并发变更或真实模型调用。

## 验证与回退

在 backend 目录对 src/finintel/transcription/entity.py 和 tests/integration/test_entity_bridge.py 运行 `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy` 均退出 0。`.venv/bin/pytest -q tests/test_correction_inputs.py --tb=short` 退出 0，2 项校对回归通过。[临时 PG 测试](../../../backend/tests/integration/test_entity_bridge.py)覆盖错场次、错版本、错锚点、同名歧义、当前版本失效、并发补投和 PT-003 输入读取。统一命令与结果见[并行记录](../M1-parallel.md)。

无新增迁移或公开 API。回退前停止样本注入，核对在途实体任务，回退 Worker 注册和调用方。保留已提交的版本关联与任务证据。

## 2026-12-18 · 发布前人工改稿与归档

[交接测试](../../../backend/tests/integration/test_entity_bridge.py)让真实离线任务处理器完成读取，在发布事务之前暂停。另一事务分别提交人工校对版本或归档原稿。恢复发布后，任务失败且没有新增实体关联，当前版本指针保持不变，旧样本也无法再次投递。校对与实体任务共用的 [版本检查](../../../backend/src/finintel/transcription/correction.py)要求原稿、已有校对文档都处于 active 状态。

命令及退出码见[第十四轮联调](../M1-parallel.md)。仅覆盖临时库与合成样本的受控交错。无需迁移，回退前停用对应样本并核对在途任务。
