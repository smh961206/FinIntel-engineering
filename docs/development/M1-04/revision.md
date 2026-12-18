# M1-04 · 校对输入与迟到修订

2026-12-17。依据 BR-05、[PT-003](../../../prompts/tasks/pt-003.md)、[增量时间轴规则](../../ai/ai-workflows.md)、[ADR-054 提案](../../adr/ADR-054.md)。本批仅限内部离线任务，保留 UI-005、UI-030、AT-005、AI-06 和 FLOW-05 正式验收。

## 输入版本

调用方在创建任务前，用 `await freeze_inputs(db, content_id, batch)` 读取同一内容及指定原始锚点的校对版本、已登记的 VersionEntity 关联和实体摘要，将返回批次传入 `timeline_draft`。没有校对和实体时仍支持上一批原始分片。校对稿须能追溯到同一原始版本与锚点。模型输入的 anchors 保留原话，new_segments 优先读校对稿，entities 使用已关联的 FinancialEntity，不从模型猜测证券代码。

[版本读取](../../../backend/src/finintel/timeline/revision.py)在准备 PT-003 和发布时复核。校对版本或实体关联改变会使旧批次失效。新任务摘要随冻结输入变化。原始证据和校对输入分别记录 VersionCitation、VersionInput。读写冲突时由调用方重新取得基准并创建批次，不自动重放旧输出。

## 缺口与修订

[生成](../../../backend/src/finintel/timeline/generation.py)继承未填补的旧缺口，回填时优先读取首个迟到区间附近的五条主题。只有实际引用的本批证据连续覆盖旧缺口，[发布](../../../backend/src/finintel/timeline/persistence.py)才能在新版本中消除该缺口。历史版本保持原状，filled_ranges 记录已回填区间，新主题按真实证据位置重排。持久录制断流不允许用转写填补。未完全覆盖的缺口仍需等待完整批次。

## 验证与限制

在 backend 目录执行。静态检查范围为 `src/finintel/timeline tests/test_timeline_delta.py tests/integration/test_timeline.py`。

- `.venv/bin/pytest -q tests/test_timeline_delta.py` 退出 0，7 项通过，覆盖中间留洞与多段连续覆盖。
- `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy` 对上述 7 个文件均退出 0。
- [临时 PG 测试](../../../backend/tests/integration/test_timeline.py)覆盖人工校对来源、实体关联变化、旧任务失效、历史版本缺口保留与迟到顺序。

未自动发现新增校对或实体，未执行实体消歧或真实模型推理。实体关联尚需上游写入；发布时锁住输入版本并复核关联，尚未压测并发写入。未改变 Prompt、Schema、数据库和 API。回退前停止新批次，保留历史版本并排查仍使用新字段的待执行任务，再同步回退时间轴模块及测试。
