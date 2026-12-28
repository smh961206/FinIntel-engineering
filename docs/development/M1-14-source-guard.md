# 直播模型任务与发布故障回归

2026-12-28。M1-14 联动 M1-03、04、07、08、09。范围为用户批准的免费防复发处理。验收区分离线、临时数据库、实际运行文件和真实新场。

| 问题 | 防护和验收边界 |
| --- | --- |
| 连接与响应故障混淆 | 连接、连接池、读写、协议中断、超限、HTTP、响应 JSON 和字段格式分别归类。模型正文结构、截断和业务校验分开。执行记录、失败范围、费用通知和下播巡检只使用固定标签。历史笼统错误不猜原因。 |
| 已付费结果丢失 | 原预留、发送标记、账本、运行、步骤和发布分开查。单请求自动总结先核费用凭据和输入归属，再合并提交已验证的运行和步骤。复用前重验。旧多步和人工链保留原协议。断电发生在收到回复至结算或检查点持久化之前仍可能需人工核对。 |
| 数据库竞争 | 授权按博主和平台账号顺序取共享锁，冲突立即退让。发布、结算、步骤保存和运行收尾仅在事务已回滚时最多再试三次，等待合计 1.5 秒。业务处理器和外呼不重跑。 |
| 迟到校对或过期基线 | 首次等文字收尾。已有冻结报告不因纯阅读排版变化失效。真实转写和校对在途需重查，内容、报告或授权变化拒绝覆盖。自动任务阻止意外退入旧时间轴。 |
| 降级混淆 | 按任务冻结版本呈现混合页来源和数字提示节数，本地汇编不计作模型补全。缺页不推算为模型完成。 |
| 排查和版本偏差 | 在 API 容器用 `python -B -m finintel.runtime.live_diagnostics --days 7`。只读快照按博主、平台、阶段、模型和配置列运行耗时与明确超时，另列窗口内更新的失败任务当前归类、全局任务中心统计、队列和数据库连接。耗时包含本地处理及该运行内的轮次。每次运行以一个样本计。未结束的运行无耗时。统计不推测旧超时。主线用 `backend/.venv/bin/python -B scripts/check_live_release.py` 比对五个服务实际挂载与容器摘要，差异按选择发布的清单核对。 |

不扩大真实供应商测试、预算、超时、模型和并发。保留原有主队列、批队列与录制隔离。已删除场次、旧核账与交付待核不改写。数字引用提前校验可能触发额外修复，继续保留运行中的原版本。无迁移，无新常驻轮询。逐实例门禁、排空和回退沿用 [M1-14](M1-14.md)。

## 提交前验证

基线 `05f9bb89`。隔离树执行以下检查，退出码均为 0。

- `ruff check` 检查本轮 Python 文件，`mypy` 检查 22 个后端文件，`backend/.venv/bin/python -B scripts/validate_final_design.py` 完成静态设计检查。
- 在 backend 运行 `PYTHONPATH=src:tests .venv/bin/python -B -m pytest -q tests/test_{live_closeout_unit,live_reading_schedule,whole*,task*,worker*,coverage,summary*,chapter*,reading*,ai*,deepseek*,timeline*,transcript_summary_plan,notice*,live_health,openapi_contract,real_correct*,live_guardrails}.py`，806 项通过。包括离线 HTTP 传输异常、并发收尾、过期和重复封存、旧模板保护。
- 在独立临时 PG17 和合成媒体上运行 `python -m pytest -m integration -q tests/integration/{test_worker_terminal_fence,test_task_delivery_pg,test_live_delivery_progress,test_notice_pipeline,test_live_progress_reuse_pg,test_worker_resume}.py`，24 项通过。包括 PostgreSQL 事务写入后注入 40P01 并复核回滚、结算凭据缺失、旧租约、站内通知、只读巡检、双平台及 Worker 三个中断点。注入回滚不等于复现生产并发死锁。未用真实供应商进行压力测试。
