# M1-04 · 校对与实体变化触发局部修订

2026-12-17。沿用 [BR-05](../../product/PRD.md)、[时间轴增量规则](../../ai/ai-workflows.md)、[ADR-054 提案](../../adr/ADR-054.md)和[输入冻结](revision.md)。仅覆盖离线 AI-06、FLOW-05 部分场景，尚未正式验收 UI-005、UI-030、AT-005。

## 扫描与发布

[修订扫描器](../../../backend/src/finintel/timeline/trigger.py)的 `changed_anchors(db, content_id)` 返回当前离线时间轴中校对版本或实体摘要变化的锚点。每版保存逐锚点实体关联摘要，未参与本批的锚点继承原摘要。旧时间轴缺少逐锚点摘要时只检测校对版本变化，须在后续批次重新纳入该锚点才能跟踪其实体变化。不会用当前关联反推历史。

宿主向 `live_maintenance` 显式传入已冻结的 PT-003 回放样本，单页至多 32 个。无样本时不运行该扫描器。每轮每场最多选一个匹配样本，要求基线、录制代次、变化锚点、校对版本及实体摘要匹配。仅支持最多五个受影响主题的 UPDATE，必须覆盖这些锚点关联的全部主题。无效结构或过期样本跳过。扫描与入队间发生变化仍由执行和发布复核。

重复扫描同一样本使用同一业务 Task 与 Outbox。生成时优先提供受影响的历史主题，成功发布推进基线，旧样本自动失效。没有引入真实生成、实体消歧、自动生成修订样本或生产 DAG。新字段仅追加在已有离线版本 payload 内，无数据库迁移或公开接口改动。回退时先停扫描，核对在途任务，保留历史证据和版本，回退本批时间轴代码。

## 验证

- backend 下 `.venv/bin/pytest -q tests/test_timeline*.py --tb=short` 退出 0，9 项通过。
- backend 下 `.venv/bin/ruff check`、`.venv/bin/ruff format --check` 和 `.venv/bin/mypy` 检查 src/finintel/timeline、tests/test_timeline_trigger_inputs.py、tests/integration/test_timeline_trigger.py，8 文件均退出 0。
- [临时 PG17 联调](../../../backend/tests/integration/test_timeline_trigger.py)覆盖维护循环发现校对、任务复用、实体变化、并发重复扫描及两轮发布。统一命令和结果见[并行记录](../M1-parallel.md)。
