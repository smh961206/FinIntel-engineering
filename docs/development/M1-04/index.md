# M1-04 · 部分报告的离线文本索引

2026-12-17。覆盖 AT-005 的部分本地场景。依据 [ARCH-39、52](../../architecture/decisions.md)、[数据库契约](../../architecture/database/design.md)、[工作流](../../../config/workflows/dags.yaml) 和 [ADR-054 提案](../../adr/ADR-054.md)。[POC-06](../poc/POC-06/report.md) 的合成语料实验已通过，真实语料、中文混合检索和引用质量仍由 M4 验收。

## 触发与发布

[扫描器](../../../backend/src/finintel/timeline/report_index.py)按版本 ID 分页，默认每页八条，寻找尚未写入 live-partial-text-v1 分块的部分报告。只扫描全部录制均为合成的场次，要求内容未归档且未归并，当前版本由离线部分报告任务以 PARTIAL_SUCCESS 发布。人工版本和不兼容版本不进入队列。

- 使用 live_final 的 index_initial_report 节点与 indexing 队列。版本 ID、内容 ID 和索引修订号决定业务任务键。重复扫描复用原任务和 Outbox。新报告版本独立建任务，保留旧版分块。
- 在事务外生成分块。报告头部每 512 个字符一块，不指定原稿锚点。每个摘录单独成块，核对正文、顺序和 VersionCitation，保留该段的原始锚点。中文按单字和相邻双字分词，连续英文数字及含小数点的词元保留。使用既有 SearchChunk、simple 全文向量列和 GIN 索引。未调用 Embedding。
- 发布时再次检查当前版本、内容、原始引用和任务权限。分块、index.updated 事件和任务成功同事务提交。索引完成不改变报告的部分完成状态。读取当前报告仍须按 current_version_id 和内容状态过滤，不能只按关键词扫描历史分块。

## 验证与限制

在 backend 目录对 src/finintel/timeline/report_index.py、tests/test_index_inputs.py、tests/integration/test_report_index.py 执行 `.venv/bin/ruff check`、`.venv/bin/ruff format --check` 和 `.venv/bin/mypy`，均退出 0。`.venv/bin/pytest -q tests/test_index_inputs.py` 退出 0，3 项通过，包含单版本建任务失败后继续扫描和日志脱敏。临时 PG17 [集成测试](../../../backend/tests/integration/test_report_index.py)覆盖并发扫描、中文全文匹配与锚点核对、过期拒绝、历史保留和发布事件，执行结果见[并行记录](../M1-parallel.md)。

仅限合成文本，不覆盖生产中文财经词库、向量召回、RRF、历史重建、跨块检索或对外查询入口。单个分块丢失后的修复、异常终态人工重跑待后续实现。无新增迁移。回退前停止索引扫描和派发，核查在途任务，保留原报告和已有分块，按索引修订号隔离。
