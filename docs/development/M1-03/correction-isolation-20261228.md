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
- 不变更 API 契约、数据库、模型、模板、权限、正式实体流程或费用策略。离线验收时未发布，随后已在本机独立上线。若需回退，逐服务按门禁和 Worker 排空处理，旧版本可能再次误读邻文或让冗余引用挤占分页。真实新场次、核查和对账、正式实体编排、长时压力与 AT-004 实播仍待验。

## 集成复验

`e84a2f5d` 与 [M1-05、M1-11](../M1-05.md#合成回收中断与诊断计量) 的 `04f00a66` 同步主线 `c7222252` 后在 `ac8321da` 复验。以下均退出 0，重复覆盖不相加。

- 22:11:37、22:12:15 主线运行 `backend/.venv/bin/python -B scripts/check_live_recovery.py --service collector`，均无受保护对象。依次执行 `bash scripts/test_m1_pipeline.sh --recording-reclaim`（4 和 5 项）、`bash scripts/test_m1_pipeline.sh --correction-isolation`（25 项），均无跳过。
- 上述后端单测追加 `tests/test_live_reading_schedule.py tests/test_worker_charge_resume.py`，237 项通过。根目录执行 `backend/.venv/bin/python -m pytest -q --tb=short scripts/test_task_context.py scripts/test_worker_resume_entry.py`，61 项通过。
- 8 个改动 Python 文件通过 Ruff、格式和 mypy。`git diff --check` 与 `bash -n scripts/test_m1_pipeline.sh` 通过。进度表与任务清单保持在途。

## 本机独立发布

2026-12-28 北京时间，`finintel-demo`。修复提交 `e84a2f5d` 已随主线合入。以各服务实际加载的 `integrity-477b0644` 版本为基础，仅叠加 `e8de6c92` 中的 `transcription/real_correction.py`、`live_reprocess.py`、`ai/prompt_review.py`（相对 `backend/src/finintel/`）。保留并行发布的完整性修复，不做迁移。

- 在 backend 预载各候选源码，核对导入路径后以 `pytest.main` 执行 `-q --tb=short tests/test_{correction_inputs,real_correction,task_correction,prompt_review_source,prompt_review_delivery}.py` 对应模块。API 89 项通过。Worker 首次按同样范围收集时缺少仅用于 API 展示的 `finintel.runtime.task_correction`，退出 2。该模块由 API 覆盖，其余四组在实时和批处理两套候选源码上各 80 项通过，两台批处理源码相同。各组复验均退出 0。
- 22:41:22 主线录制器门禁无保护对象。用 `scripts/test_m1_pipeline.sh --correction-isolation` 的隔离副本初始化临时 PG17，运行 `python -m pytest -q --tb=short -o pythonpath=<实时Worker候选源码> -m integration tests/integration/test_correction_isolation.py`，6 项通过，退出 0，无跳过。四实例使用各自镜像在断网只读临时容器验证入口与模块导入。
- 逐服务取得发布锁，复核实际基线、候选及回退摘要。切换前后执行 `backend/.venv/bin/python -B scripts/check_live_recovery.py --service <服务>`，均无保护对象。API 独立执行 `docker compose … up -d --no-deps --no-build --pull never --wait --wait-timeout 95 api`。按 [M1-14](../M1-14.md) 依次执行 `scripts/worker_rollout.py --service <实例> --compose-file <配置> --env-file /dev/null --candidate-src <源码>` 预检，再以 `--execute --expect-plan <摘要>` 逐台排空、切换和复核接单、积压及费用，均返回 `verified`，退出 0。

| 服务 | 实例切换 | 运行源码摘要前 12 位 | 复核完成 |
| --- | --- | --- | --- |
| api | faa50f84f00d → 273f78d5a4e7 | 33480fd0e18e | 22:43:52 |
| batch-worker-1 | f624e5006d75 → beb27ed69d8f | 8022dd70293d | 22:44:41 |
| batch-worker-2 | e31e54503479 → 7549b711575c | 8022dd70293d | 22:45:05 |
| worker | 9bfa222a3a6f → d4e583af7ee1 | ee7297855706 | 22:45:30 |

22:47:19 持锁复核，9 个服务健康，`/api/v1/health` 正常，四实例运行源码与各自候选一致，重启和抽查错误行均为 0，无待核交接。非目标服务保持不变，录制器实例、启动时间、重启次数及挂载未变。自 22:43:13 起，抖音 3 个和 B 站 1 个监控均成功返回，均离线，无重叠录制、新增缺口、任务、费用预留或账本记录。复核时运行中、排队任务和未结预留均为 0。

本机证据在 `data/releases/correction-e8de6c92-JK0PH0Tx/`，逐服务保留候选、回退引用、`*.verified.json` 及汇总 `verified-*.json`。未执行回退。回退前须重新持锁核验现用版本与后续发布，按上述门禁逐实例处理。本次未触发真实校对或付费验证，AT-004 仍待真实场次验收。
