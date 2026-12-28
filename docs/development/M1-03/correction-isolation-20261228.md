# M1-03 双场校对、重复派发和实体交接

2026-12-28，基线 `5c92bb12`。关联 AT-004、FLOW-04、DB-05、UI-038 及 [ADR-179](../../adr/ADR-179.md)、[ADR-304](../../adr/ADR-304.md)。在隔离 PG17、合成 WAV 和 HTTP 替身上执行。开发侧 Token 额度不可见，没有实际供应商调用。沿用现有运行时、进程和费用测试设施，无新依赖。

## 复现与处理

- 定向运行 [校对隔离测试](../../../backend/tests/integration/test_correction_isolation.py)。首组 2 失败、1 通过，补充组 2 失败，均退出 1。文档归到其他内容后，原邻文仍可被读入，人工重做识别预览也未阻止。任务自身改成其他内容的对照已能阻止外呼。第一片增加 10 个同时间引用后，跨部分与同部分两组均占满 8 行，第二片本轮未派发。
- [自动校对](../../../backend/src/finintel/transcription/real_correction.py)先按分片分页，按成功识别回执核验版本、原文、分片、媒体、时间与精度。异场文档不参与校对或提供邻文。复用邻文查询的人工重校与评测一并受保护。[人工预览](../../../backend/src/finintel/live_reprocess.py)按同场和文档种类读取，校时派生版本保留原父版本复核。[历史评测](../../../backend/src/finintel/ai/prompt_review.py)核验原稿文档归属及有效性，保留合法历史版本。原稿、人工版本、旧任务及账本不改。
- 两个独立进程按同一顺序分别扫描两场、竞争相同的四份校对。检查各请求的前后文、任务与场次、发布版本来源。每份只有一次成功、另一次拒绝重复执行，四次尝试、四笔模拟结算。只覆盖短时竞争，没有持续压力或真实费用样本。
- [实体交接](entity.md)在发布前另行提交目录变化。外部键变更拒绝旧发布，按新摘要重建任务，只有一项实体关联。同名歧义保持阻断。保留人工改稿、原文归档和局部时间轴修订对照。仅验证已登记 fixture 实体，不自动引入 PT-007 或正式目录。

## 验证与边界

- 录制保护复查为空，`bash scripts/test_m1_pipeline.sh --correction-isolation` 退出 0，25 项通过，无跳过。入口首次接线时未识别参数，退出 2，修正后按完整模块运行。
- 在 backend 运行 `.venv/bin/python -m pytest -q --tb=short tests/test_{real_correction,task_correction,correction_inputs,prompt_review_source,prompt_review_delivery,transcription_asr_prior,transcription_asr_parent,transcription_asr_legacy,transcription_asr_resume,transcription_resend}.py`。首轮 185 通过、6 失败，评测模拟未提供文档查询，补齐后 191 通过，退出 0。`backend/.venv/bin/python -m pytest -q scripts/test_worker_resume_entry.py --tb=short` 49 通过。
- 不变更 API、数据库、模型、模板、权限、正式实体流程或费用策略。本轮未发布。若需回退，逐服务按门禁和 Worker 排空处理，旧版本可能再次误读邻文或让冗余引用挤占分页。真实新场次、核查和对账、正式实体编排、长时压力与 AT-004 实播仍待验。

## 集成复验

`e84a2f5d` 与 [M1-05、M1-11](../M1-05.md#合成回收中断与诊断计量) 的 `04f00a66` 同步主线 `c7222252` 后在 `ac8321da` 复验。以下均退出 0，重复覆盖不相加。

- 22:11:37、22:12:15 主线运行 `backend/.venv/bin/python -B scripts/check_live_recovery.py --service collector`，均无受保护对象。依次执行 `bash scripts/test_m1_pipeline.sh --recording-reclaim`（4 和 5 项）、`bash scripts/test_m1_pipeline.sh --correction-isolation`（25 项），均无跳过。
- 上述后端单测追加 `tests/test_live_reading_schedule.py tests/test_worker_charge_resume.py`，237 项通过。根目录执行 `backend/.venv/bin/python -m pytest -q --tb=short scripts/test_task_context.py scripts/test_worker_resume_entry.py`，61 项通过。
- 8 个改动 Python 文件通过 Ruff、格式和 mypy。`git diff --check` 与 `bash -n scripts/test_m1_pipeline.sh` 通过。进度表与任务清单保持在途。
