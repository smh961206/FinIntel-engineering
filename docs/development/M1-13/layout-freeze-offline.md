# R4 / M1-13 · D09-12 排版与整场总结冻结离线评估

2026-12-27，在 `517d6130` 基线上核对 [D09-12](../../product/confirmed/content.md) 与 [ADR-313 第 3 项](../../adr/ADR-313.md)。评估仅覆盖 [M1-13](../backlog.yaml) 的这个子项，未验收 UI-044。

**首次派发仍会等待纯排版。** 在来源、文字、校对、范围和缺口已稳定的合成场次中，唯一在途任务为 PT-026 时，正式 PT-010 分章没有派发计划。撤去排版任务后立即得到首个分章计划。已有冻结结果可以继续使用，未观察到排版引起的额外总结任务。供应商调用次数与实际扣费未测。

## 复现与对照

[专属测试](../../../backend/tests/test_r4_layout_freeze.py) 使用同一场次的一条已校对分片和一个已知尾部缺口。模拟数据库结果行、外层授权、提示词快照来源、报告头和任务创建接口。实际执行阅读断点编译与投影、原稿和校对引用读取、覆盖计算、冻结摘要、阶段选择、请求前复核及发布前检查。普通在途任务按 PostgreSQL 方言编译后的查询种类匹配，未在数据库执行 SQL。

| 单独改变的条件 | 观察结果 |
| --- | --- |
| 首次派发前仅 PT-026 在途 | 默认 `freeze_report` 抛出“仍有在途文字任务”。自动调度先取得摘要，随后返回空计划。进度为 `TEXT`，结束排版后变为 `DISPATCH`。 |
| 已有相同场次、摘要和发布基线的分章 | 排版期间重扫保持同一请求幂等键。分章成功后复用该页及运行来源，下一请求为 `overview:0`。发布前仍拒绝已变化的报告基线。 |
| 同文由一段改为两段 | 阅读版本和段尾确实变化，句尾、冻结覆盖、摘要及首个请求幂等键不变。模拟已发布同摘要报告，排版在途及结束后两次扫描均未调用 `create_task`。 |
| 转写或校对仍在途 | 首次调度、已有任务接续和请求前复核均受阻。 |
| 原稿版本、原始锚点、校对版本、正文、起点、缺口原因分别变化 | 六组均改变摘要与请求幂等键。旧计划在请求前失效，旧报告在发布前因覆盖变化被拒绝。正文单字段对照只用于验证敏感性，实际改稿应生成新版本。 |

## 修复建议与范围

1. [analysis.py](../../../backend/src/finintel/timeline/analysis.py) 的 `AnalysisHandler.plan` 已通过 `freeze_report(recheck=True)` 取得摘要。首次派发在 `not started` 分支又用默认 `pending_text(content)` 检查，重新纳入阅读排版。正式 PT-010 路径可在第二次检查中仅排除排版，保留对转写和校对的复查。复用 [closeout.py](../../../backend/src/finintel/timeline/closeout.py) 既有查询，避免全局改默认值影响离线部分报告和历史路径。
2. [progress.py](../../../backend/src/finintel/timeline/progress.py) 同步核对 `closeout_wait` 的文字等待提示、过期租约归因和无总结任务时的等待计时。排版自身的失败和恢复仍应在排版进度中显示。[notice_pipeline.py](../../../backend/src/finintel/notice_pipeline.py) 的 `_still_missing` 也按默认条件过滤总结缺失提醒，需同步核对。
3. [live_reprocess.py](../../../backend/src/finintel/live_reprocess.py) 的人工预览和 [review.py](../../../backend/src/finintel/timeline/review.py) 的历史复核也调用默认 `ready_coverage`。这两处仅作静态记录，需分别确认适用范围。保留费用未知先对账、权限、人工版本、封存、音频、引用及发布基线检查。当前证据无需改变摘要、提示词、数据库或费用契约。
4. 获准实施后，将本文件对应的首次派发和进度现状断言改为目标行为，同步调整 [既有调度测试](../../../backend/tests/test_summary_stage_recovery.py)。隔离 PG17 回归可在 [下播流程](../../../backend/tests/integration/test_analysis_pipeline.py) 现有迟到排版场景前增加首次排版并行，核对任务数、请求与结算记录，保留 [冻结校验](../../../backend/tests/integration/test_transcript_final.py) 的转写和校对反例。

## 验证记录

独立分支 `codex/r4-layout-freeze-c051`。测试提交依次为 `e4932a37`、`3ed71573`。从工作树根目录进入后端，使用本机已有虚拟环境及本工作树源码。

```sh
cd backend
export PATH=/Users/shenminghui/FinIntel-engineering/backend/.venv/bin:$PATH
export PYTHONPATH=src:tests PYTHONDONTWRITEBYTECODE=1
ruff format tests/test_r4_layout_freeze.py
ruff check tests/test_r4_layout_freeze.py
MYPYPATH=src:tests mypy --follow-imports=silent tests/test_r4_layout_freeze.py
python -B -m pytest -q tests/test_r4_layout_freeze.py --tb=short
```

最终各命令退出码均为 0。专属测试 13 项通过，包含对当前阻塞的复现。未执行 PG17、锁竞争、完整 Worker 重启、真实发布、平台、媒体或付费验证。仅新增测试及本报告，无生产变更、迁移或服务切换。撤回时按提交逆序移除评估文件即可。
