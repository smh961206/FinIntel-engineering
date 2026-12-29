# M3-01 · 两场午间直播上游评测

[单场评测决策](upstream-replay-decision.md)由调度分支 ADR-331 限定批准。主责 M3-01、M1-03、M1-04。独立报告不替代调度方的发布记录。原隔离试验的 PT-003 1.3.4 及 PT-010 1.3.9 概览不计为本轮正式发布证据。

## 发现与修复

- 旧时间轴回放用整场封存态重建直播期请求，受到迟到缺口和水位变化影响。af4eb836 用已结算首轮请求双重摘要和原文、版本、实体、基线逐项复核。校对及分段账号模式从原任务绑定唯一场次并复核阶段授权。保留原有单场和下一场限制。
- 五场历史校对 3875 次，55 条建议中 16 条自称确定，采纳 0 条。224 个输入带有全局词条，无批准别名命中目标原稿，未发现个人别名。不能仅为提高采纳率放宽词典或把简称扩写视为纠错。6afe9e23 提高已批准词对的筛选优先级，同步校对、分段、时间轴的提示词和验证，包括口述金额断点、数字单位、模拟发言与结构化修复提示。正式 A/B 每侧仅一轮，不验证生产修复轮成功率。
- 首个 PT-026 正式任务在发送前失败。共享 Flash 适配器注册的是校对 pilot，分段场景误用它才导致授权类型不符。4fd954bf 在 Worker 组装时分别注入阶段授权。缺授权继续拒绝。共享供应商、费用、单场绑定和发布规则不变。
- 无数据库迁移。回退前逐实例排空任务并对账。模板按已验证版本创建回退版本，不删除任何旧稿。重算支持另见独立分支 codex/upstream-batch-1229。此处没有发起历史重算、ASR、发布、部署或推送。

## 离线检查

工程锁定环境，backend 下设置 PYTHONPATH=src:tests。候选 253 项通过，AI 契约校验通过。共享适配器修复后单独回归 90 项通过，Ruff、mypy 均通过。开发侧 Token 余额不可见。未使用真实凭据运行单元测试。

```sh
python -m pytest -q tests/test_upstream_evidence.py tests/test_live_evidence.py tests/test_live_window_summary.py tests/test_timeline_heading.py tests/test_transcript_prompt_examples.py tests/test_ai_strict_validation.py tests/test_prompt_governance.py tests/test_ai_prompts.py tests/test_prompt_review*.py tests/test_review_window_snapshot.py tests/test_analysis_review.py tests/test_summary_review_input.py tests/test_pt010_chapter_replay.py tests/test_reading_layout.py tests/test_real_correction.py tests/test_correction_inputs.py --tb=short
python -m pytest -q tests/test_prompt_review*.py tests/test_analysis_review.py tests/test_summary_review_input.py --tb=short
python -m ruff check src/finintel/ai/prompt_review.py src/finintel/entrypoints/worker.py tests/test_prompt_review_source.py
MYPYPATH=tests python -m mypy src/finintel/ai/prompt_review.py src/finintel/entrypoints/worker.py tests/test_prompt_review_source.py
```

## 正式评测

评测标识 `ADR331-upstream-6afe9e23-1229-flash-CNY1.50`，DeepSeek Flash，每侧最多 8192 Token，逐单按 UTF-8 字节上界和托管高峰费率计算费用上限。排他锁内在调用前检查全账号保护、三层版本、冻结输入及批内结算，结束核验录制器实例、启动时间和重启次数。直接通过 TaskRuntime 提交正式评测业务任务，按 AgentRun、预留及账本复核。通过表示双侧核验和 check_release_evidence 通过，内容结论另列。

| 午场 | 模板与版本 | 正式评测任务 | 判定 | 已结人民币元 |
|---|---|---|---|---:|
| 29 日 | PT-003 V8 → V10 | ba0cc516-1c31-5e11-9347-b5b565facc7c | 双侧通过，7.237 秒、5.403 秒 | 0.02954544 |
| 27 日 | PT-025 V2 → V5 | f2add756-ad84-5d7b-9fea-6072837388f7 | 双侧通过，1.641 秒、0.773 秒 | 0.00443632 |
| 29 日 | PT-026 V4 → V5 | bfe1c049-80a2-5fbf-ba63-7f0778585d6a | 授权装配错误，未发送 | 0 |
| 27 日 | PT-003 V8 → V10 | b023f419-d48f-5788-a38c-5d75426aad7f | 基线 invalid_json，未调候选 | 0.00909888 |
| 27 日 | PT-026 V4 → V5 | 8425516c-1d67-539b-b562-a5be418fbd46 | 修复部署后基线已发送，费用未知，未调候选 | 待核 |

- 时间轴 1.3.3 对 1.3.5。按核心信息、原意归属、数字术语、条件风险、去重密度、可读性六项人工评分，A 25/24/15/12/9/9，B 22/25/15/15/9/8，均为 94。双侧都保留情绪相对基本面的双向偏离。B 避免将估计写成定论，也省去了有意义的数量旁证。旧版在银行股样本无效，未核实新版资金成本、ETF 数字与模拟归属的跨场改善。
- 校对 1.0.4 候选对正常简称没有多余扩写。该负例按保留原词 100、不必要的存疑提议 80、确定误改 0 评分，从 80 到 100。没有批准词对的音近疑词已选出但未发送，不能确认正例召回或采纳提升。分段 1.0.4 无合格对照。上列评分均为非盲抽样，不能证明整体质量提升或自动满足发布要求。
- 5 笔 reported 合计 0.04308064 元。另有一笔 unknown 预留 0.08264000 元，合计占用 0.12572064 元。运行 fbb9316e-069e-444e-88d1-8d063e7b29e1，预留 6c1cf4a1-919f-476e-8316-e720abeee9ec，北京时间 15:24:09 至 15:27:09。仅有请求快照，无供应商请求号、回执、费用明细或候选输出。任务失败后批次核账拒绝继续，排他锁随批次退出释放。正式只读预览 `python -m finintel.entrypoints.reconcile_live_unknown --task-id 8425516c-1d67-539b-b562-a5be418fbd46` 确认待核。未改账、未重发。须先取得可核对的逐笔凭据和对账授权。
- 全账号录制检查在批前及 15:28:13 复核无受保护对象。录制器实例、启动时间一致，重启数 0。无下游任务直接依赖此未知评测。其他批次单独核账。本轮停止新增调用，保留正式稿和历史版本，交由调度方独立审核。

### 15:30 对账更新

调度方获授权按 ADR-241 保守入账。只读复核 27 日 PT-026 预留已转 settled，账本 82b37018-d41e-408b-9db0-eec240065d08 为 reconciled，金额 0.08264000 元，实际供应商费用仍不可确认。与前五笔合计 0.12572064 元，不重复计算。独立整场评测 502e4603 在 181.758 秒后也出现 UNKNOWN_EXTERNAL，触发停止条件，未再建单、重发或发布。整场评测费用另计。

### 调度结果补记

以上保留各次评测当时的状态。两笔未知预留均已获逐笔批准按上限记账，未重发。校对 V5 已发布，其余三项保留原版。最终记录见[五场交付](quality-delivery-1229.md)。
