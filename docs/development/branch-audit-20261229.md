# 2026-12-29 主线分支核对

基线 `c7030e4b`。远端仅 master，本地原有 151 个分支，其中 30 个分支头不在主线祖先中。按提交、分支差异、路径、函数和现有回归筛查，按内容移入，保留历史引用。以下判定用于本次集成，不能作为删除分支或清理工作树的依据。

## 取舍

分支名省略 codex/ 前缀，最后一行保留原名。

| 分支 | 处理 |
|---|---|
| m110-task-scope-XC63mAx0 | 取 98113029。UI-041 在临时 PG17 验 251 项部分成功任务、6 页金额排序、11 条预留跨页和组合定位。51 个待核加 1 个等待授权，逐项断言新分类与汇总。真实费用及大集合性能待验 |
| m113-audio-tail-febc、r4-layout-freeze-c051 | 取 a1609017、b727ceca。隔离 FLV 后台复查，补齐分章运行编号、摘要及报告头复核。保留[音频](M1-13/audio-tail-offline.md)及[排版](M1-13/layout-freeze-offline.md)原基线。UI-044 仅评估，D09-12 首次总结仍等待排版，未改变派发语义 |
| m201-bili-pages-2de7、special-candidate-180a | 取 ce815bda 及组合分支的[分 P 说明](M2-01/bili-parts-offline-20261227.md)。相同提交只取一次。AT-046、047 待正式集成 |
| m107-pt010-coverage-0e65 | e88c7511、1162f183 已覆盖长页和修复候选。保留主线来源说明。01597405 后校验器仍逐条报告缺项，运行结果使用固定码。检查同类 reason 断言、任务上下文和分章恢复，不回退脱敏 |
| m114-catchup-180a、m114-charge-resume-c051、m114-dispatch-089d、m114-manifest-resume-f607、m114-worker-bootstrap-32d4、m114-worker-control-476f、m114-worker-resume-8H4dmCT8、m114-worker-rollout-6d87、worker-backlog-vCv0doUt | 主线已有追赶、费用、清单、控制与交接实现，未发现需独立补入的入口。保留[现行交接](release-20261229.md) |
| live-analysis-repair-ef9873d2、live-window-integrity-20261223、summary-coverage-20261223、topic-recovery-8582 | 历史修复及发布记录。复核同路径分析、窗口、覆盖和阅读入口，保留后续版本 |
| player-controls-1228、r2-m111-live-ysld、task-details-drawer-20261223、task-ux-321、ui-task-detail-ready-20261223 | 旧版发布切片、字幕与抽屉已演进到 5e25f5a4、24d6b168、53e608cb 等，保留现行任务中心、阅读及播放 |
| m0-final-integration、m0-final-integration-final、m0-final-mainline-integration、poc03-stage-b2-independent-20261214 | 多基线历史集成与 POC 快照。现行 B2 脚本已有 3e1d9786，旧契约、构建产物和授权不回灌 |
| m102-reliability-20261219、release/adr-298-20261226 | 旧录制恢复及定向发布，主线已有后续录制生命周期实现，保留主线 |

独立工作树另查暂存和未暂存差异。异常归档、交付超时、长尾重放和任务中心分别对照 41a2348f、d748e06d、1d565eb1、ef46d8f2 等。保留核验副本、临时测试脚本、旧文档与未跟踪产物。两个额外游离提交 f9930f0e、c83f8968 未发现独有的新入口。未对旧发布逐一复部署或证明所有历史行为等价。

## 验证与回退

旧用例首次有 3 项不兼容，临时 PG 汇总断言 1 项过期，扩展回归另有 2 项原因码断言过期。更新测试数据与断言后，以下命令退出 0。录制保护复查无对象，临时库与业务库隔离。6 个 Python 文件通过 Ruff 检查、格式和 mypy，shell 通过 bash -n。

```sh
backend/.venv/bin/python -B scripts/check_live_recovery.py --service collector && nice -n 15 bash scripts/test_m1_pipeline.sh --task-scope  # 1
cd backend
PYTHONPATH=src:tests:../scripts python -B -m pytest -q tests/test_{r4_audio_tail,r4_layout_freeze,bili_parts,bili_part_intents,bili_refresh,pt010_chapter_coverage,task_context,chapter_recovery,task_filters,summary_stage_recovery}.py --tb=short  # 207
```

仅新增离线意图生成模块，无运行调用方、配置、队列、迁移或页面变化。未切换服务、访问真实平台或调用付费模型。需要回退时按任务撤销对应提交，不改数据库与运行实例。
