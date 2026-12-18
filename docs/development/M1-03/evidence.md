# M1-03 · 按任务核查 Fake ASR 证据

2026-12-17。沿用 [BR-09、AT-004](../../product/PRD.md)、[UI-008](../../design/ui-ux.md)、[任务运行时](../../architecture/task-runtime.md)和 [ADR-054 提案](../../adr/ADR-054.md)。只读核查不改变录制、预算、重发或恢复决定。

## 使用

在 backend 目录配置本地测试库 FININTEL_DATABASE_URL，从[分页清单](review.md)取一个任务 UUID，运行以下命令。

```bash
.venv/bin/python -m finintel.entrypoints.review_asr --task-id "$TASK_ID"
```

不能同时传入 --limit 或 --after。退出 0 表示当前快照没有提示，1 表示有核查项，2 表示参数、任务范围、归属或数据库读取异常。清单和详情各自使用独立的只读一致性快照，状态可能变化。

[详情](../../../backend/src/finintel/transcription/evidence.py)按任务、尝试、运行、预留、账本的外键关系查询，不使用响应中的 ID 查找其他记录。每个账本条目一行，未记账的尝试也保留，不能用 attempts 行数计算重试次数。holds 只展示本任务、本输入媒体的 ASR 保护及释放标记。输出不含正文、媒体路径、供应商请求号和原始错误。

| checkpoint | 判读 |
| --- | --- |
| ABSENT | 当前没有暂存响应，结合 issues 判断是否缺证 |
| UNCHECKED | 有暂存但此状态未完成核验，例如处于提交或排队阶段 |
| VERIFIED | 已确认响应和账本绑定，仍须按恢复规则核对重放资格 |
| INVALID | 核验失败，不能据此恢复 |

## 验证与回退

- backend 下对 transcription/evidence.py、transcription/review.py、entrypoints/review_asr.py 和 tests/integration/test_asr_evidence.py 执行 `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy`，最终均退出 0。
- `.venv/bin/pytest -q tests/test_transcription.py tests/test_reschedule_inputs.py tests/test_correction_inputs.py --tb=short` 退出 0，14 项通过。命令混用 --task-id 和 --limit 32 按预期退出 2。
- [临时 PG 测试](../../../backend/tests/integration/test_asr_evidence.py)覆盖无尝试、已结算失联、替换为其他任务响应和原有证据隔离。实际执行结果见[并行记录](../M1-parallel.md)。

无迁移和公开接口。回退时撤下单任务命令选项和关联查询，保留清单、账本与媒体保护。未测真实供应商和超长尝试历史。

## 第十轮 · 对账与一次性批准

核查清单与详情按同一规则查验最新失败或失联尝试的 Fake 对账凭据。运行须为已结束的 UNKNOWN_EXTERNAL，输入、配置、预留请求键、对账条目键、供应商和模拟费用标记须一致。对账仍由预算服务执行，重发仍须经过[专用批准流程](reschedule.md)。核查不触发重发。

| 阶段 | issues 或状态 | resend_ledger_id |
| --- | --- | --- |
| 提交后结果未知 | UNKNOWN_COST | null |
| 已对账，等待人工核查 | RESEND_REVIEW | null |
| 已批准并排队 | QUEUED | 最新尝试核验通过的对账条目 UUID |
| 新尝试已领取 | 由当前任务决定 | null |
| 批准引用来自其他尝试、与当前状态不符或对账凭据不合格 | RESEND_LEDGER_INVALID | null |

批准引用只在详情返回，历史账本仍按任务外键展示。详情中的批准字段不能代替领取时的权限检查。核查不证明供应商真实扣款或媒体文件仍能读取。

在 backend 目录对 transcription/evidence.py、transcription/review.py 和 tests/integration/test_asr_evidence.py 运行 `.venv/bin/ruff check`、`.venv/bin/ruff format --check` 和 `.venv/bin/mypy`，最终均退出 0。上述 14 项单测复跑退出 0。新增临时 PG 用例核查对账前后、同一媒体保护、跨任务替换批准引用和恢复，结果见[并行记录](../M1-parallel.md)。无新增迁移。回退时同步撤下详情新增字段与清单分类，保留账本和已登记批准。
