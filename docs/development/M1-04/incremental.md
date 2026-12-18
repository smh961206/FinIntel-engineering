# M1-04 增量时间轴离线发布

2026-12-17，进行中。遵循 [PT-003](../../../prompts/tasks/pt-003.md)、[Schema](../../../schemas/ai/timeline-delta.schema.json) 与[工作流](../../ai/ai-workflows.md)。复用已有表、任务、事件和版本，未新增迁移、外部请求、模型或 Prompt。

## 处理链路

- [内部任务](../../../backend/src/finintel/timeline/__init__.py)通过 `runtime.create_task(timeline_draft(content_id, batch))` 入队，队列为 realtime_analysis。仅接收受控离线输出。摘要包含内容、会话、录制代次、前版、证据、缺口与增量，重复任务复用原键。Schema 随 PT-003 manifest 加载。宿主提供会话与锚点白名单，模型只能提交 delta。
- [操作归约](../../../backend/src/finintel/timeline/delta.py)支持 APPEND、UPDATE、EXTEND、MERGE、SPLIT、CLOSE。宿主生成主题键。引用使用原始 ASR 锚点 UUID，时间取真实片段区间，不接受模型时间。拒绝跨分 P、跨缺口、已关闭主题重开、拆分丢失证据与未知引用。合并和拆分记录旧键映射，更新保留历史锚点。情报、预测及核验提案仍未接入，含此类操作的批次整体拒绝。
- [版本发布](../../../backend/src/finintel/timeline/persistence.py)在 Task 完成回调中执行，TaskRuntime 负责 Attempt 权限与提交。锁定会话，核对最新 run 及同场租约代次。允许租约已释放的尾批。锁定时间轴文档，检查 base、原始证据及内容归属，拒绝覆盖人工或不兼容版本。引入录制缺口，已知缺口只有被原始证据覆盖后才可清除。发布整版主题、完整引用与输入、当前指针和领域事件。每条主题第一锚点进入关系字段，完整列表保存到版本 payload 的 entry_anchors。模拟批次标记 simulated，限隔离样本。
- 旧 base、证据失配、会话冲突或非法操作不会部分发布。重编译、模型修复、自动处理乱序水位、实时调用 PT-003、费用及五路延迟评测待接入。调用方仍须提供明确的 ASR 缺口清单。历史逐字稿校对版本选择未实现。

## 验证

在 backend 执行，代码检查范围为 `src/finintel/timeline tests/test_timeline_delta.py tests/integration/test_timeline.py`。

| 命令 | 结果 |
| --- | --- |
| `.venv/bin/pytest -q tests/test_timeline_delta.py` | 退出 0，6 项通过。覆盖全部六种已支持操作的 Schema、幂等、旧证据、关闭状态、缺口、跨分 P、合并拆分和无效操作 |
| `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy` 加上述范围 | 退出 0 |

[临时 PG17 回滚测试](../../../backend/tests/integration/test_timeline.py)依赖 M004_APP_ASYNC_DSN，联合执行 `bash scripts/test_m1_pipeline.sh` 退出 0，6 项通过。含独立时间轴事务和录制到转写、APPEND、拒绝过期版本的链路。没有变更数据库结构。回退时先暂停离线任务投递，待在途任务终止后撤回 handler 注册、上述模块及测试。已发布版本与历史引用保留。
