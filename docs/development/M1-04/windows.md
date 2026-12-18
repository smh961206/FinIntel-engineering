# M1-04 · 跨窗口修订

2026-12-17。依据 [BR-05](../../product/PRD.md)、[PT-003 输入范围](../../ai/ai-workflows.md)、[ADR-054 提案](../../adr/ADR-054.md)。本轮覆盖 AI-06、FLOW-05 的离线局部修订。UI-005、UI-030、AT-005 仍待正式验收。

## 规划和串联

[规划器](../../../backend/src/finintel/timeline/trigger.py)的 `revision_windows(db, content_id)` 返回当前基线下的窗口计划。按时间轴主题位置遍历变化锚点，收集每个锚点关联的全部主题，合计超过五个主题时切到下一窗口。共享锚点的所有引用须在同一窗口完成，防止首个主题发布后推进摘要导致其他主题漏修。单个锚点关联超过五个主题时明确拒绝，需要独立复核。不同锚点可以在后续窗口再次修订同一主题。

- 每个窗口记录基线版本、主题键和锚点集合。主题键和锚点为多对多关系，编排方应按该基线的 entry_anchors 获取具体映射。
- 默认只处理校对和实体关联变化。将 include_missing 设为 True 可纳入缺少历史摘要的证据。缺少摘要的锚点须走显式补齐路径。
- 每轮只提交一个窗口的冻结回放样本。宿主使用 freeze_inputs 冻结该版本输入，交给 scan_revisions 匹配。成功后重新规划、重新冻结下一轮。旧基线的剩余样本作废，禁止仅改版本号复用输出。
- [生成阶段](../../../backend/src/finintel/timeline/generation.py)优先提供受影响的历史主题，空余位置按现有缺口邻近度和时间顺序补足。受影响主题超过五个时拒绝，防止静默截断。真实生成、自动采样和生产 DAG 未启用。

## 旧版摘要

显式调用 `revision_windows(db, content_id, include_missing=True)` 规划。宿主为缺少摘要的窗口构造 `rebuild_entities=True` 的 Batch，冻结本次输入并提供对应 UPDATE 样本。普通扫描不会将缺少键视为出现了实体变化。已存在且值为 null 的键表示该锚点已核验、当时无实体。

[发布事务](../../../backend/src/finintel/timeline/persistence.py)再次校验基线、输入和主题覆盖，并要求存在尚未记录摘要的锚点。新版本以 `rebuilt_entity_anchors` 标记本轮补齐范围，保留前版原始内容。不推断历史时点的关联。旧任务未携带该标识时使用原序列化方式，无数据库迁移。回退前应先处理含新增标识的在途任务。

## 验证与回退

在 backend 目录执行。静态检查范围为 src/finintel/timeline/{generation,trigger}.py、tests/test_window_inputs.py 和 tests/integration/test_timeline_windows.py。

- `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy` 检查上述四文件，均退出 0。
- `.venv/bin/pytest -q tests/test_window_inputs.py tests/test_timeline*.py --tb=short` 退出 0，11 项通过，覆盖跨窗口共享锚点和单锚点超限拒绝。
- [临时 PG17 联调](../../../backend/tests/integration/test_timeline_windows.py)包含六个主题分两批提交，检查实际送入 Fake 运行时的主题、旧样本失效、两次发布的父版本链与最终修订结果。统一运行结果见[并行记录](../M1-parallel.md)。

未改 API、数据库或 Prompt。回退前停止窗口派发，核查在途任务，保留已生成版本并同步回退规划器和生成端。
