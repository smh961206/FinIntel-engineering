# M1-08 / UI-037 评测异常归档

## 2026-12-30 定案前核对

任务中心收录直播提示词评测失败，但只给五阶段及特定旧任务提供归档入口。目标是在当前页选择合格失败，一次确认，逐项校验，保留失败、费用与撤回入口。GitHub 检索 `org:django django in:name` 和 `org:TanStack table in:name`，再核对官方标签。两库检索时未归档，仅核实所列版本，未验证最新维护状态或性能。

| 参考 | 同一场景下的判断 |
|---|---|
| Django 5.2.4 [后台动作](https://github.com/django/django/blob/5.2.4/django/contrib/admin/actions.py#L37-L74)、[选择确认测试](https://github.com/django/django/blob/5.2.4/tests/admin_views/tests.py#L1576-L1584)、[修复记录](https://github.com/django/django/blob/5.2.4/docs/releases/5.2.4.txt) | 后台表单按选中对象确认并复查权限与保护，记录操作。借鉴两步确认，沿用现有单项条件写入，不引入 Django 或删除语义。 |
| TanStack Table v8.21.3 [页内选择](https://github.com/TanStack/table/blob/v8.21.3/packages/table-core/src/features/RowSelection.ts#L255-L270)、[选择测试](https://github.com/TanStack/table/blob/v8.21.3/packages/table-core/tests/RowSelection.test.ts#L25-L53)、[发布](https://github.com/TanStack/table/releases/tag/v8.21.3) | 按行标识控制可选范围，空选择不提交。现有列表自行按任务编号及关注版本选择，避免引入表格运行时或跨页误选。 |
| 本机现有机制 | 复用关注标记、审计、会话与版本冲突检查。串行请求避免瞬时并发，单项失败时停止并提示核对已完成数量。只借鉴设计，无新增依赖或源码复用。 |

## 实施与验收

沿用现有 PUT、会话与 CSRF、If-Match、设置和审计，详情提供撤销。已结束的正式直播评测由后端核对失败原因、结束状态、费用与待核证据。页面只接受服务端发放的关注版本，按页选择，提交期间禁止重复确认。首页最多五项，使用现有任务分类在必要时补查业务任务。无需迁移或更新消费者。详见 [ADR-316](../../adr/ADR-316.md)。

- 独立工作树运行 Ruff、mypy 通过。backend 以项目解释器执行 pytest -q tests/test_task*.py tests/test_prompt_archive.py tests/test_prompt_review*.py，246 项通过。临时 PG17 使用 test_m1_pipeline.sh 的隔离初始化，运行 test_task_delivery_pg、test_live_delivery_progress、test_notice_pipeline、test_live_progress_reuse_pg，15 项通过。合成账单分别创建，覆盖上限估算拒绝、缺凭据、未知响应、两平台、归档、撤销和旧版本冲突。
- Web 定向 ESLint、pnpm api:check、pnpm build 通过，既有 HLS 包超过 500 kB。Vitest 任务中心、总览、App、处理建议、交互和现行清单 6 个文件 185 项通过。生产构建在隔离 Chrome 合成接口下，390 和 1360 像素各验证 17 选中、3 排除、键盘取消、确认、逐项版本和完成提示。未调用真实模型。
- 真实操作只限逐项核实的 17 个编号和修订。保留 8425516c、502e4603、74fbaa62 待核。不能用更晚新增的待办填补数量。合入、部署与实际归档结果按 M1-08-REVIEW 交付记录、发布回执和 task.exception.review 审计分别核对。
- 回退沿发布锁和逐服务录制检查，先 Web 后 API，各自恢复原只读挂载。旧 API 无评测重新关注入口，如需撤销业务归档，在回退前用新 API 逐条重新关注。保留操作历史及账本。

## 最新主线发布交接

2026-12-30，任务 M1-08-REVIEW 的交付 7 合入本机 ab9d46b7，干净合并树 c25203b4 在证据 7 通过 246 项。ADR-341 保留原状态并改用标准字段，修复主线已有的状态解析失败。架构关系、最终设计、运行契约及任务、界面文档和 ADR 测试 23 项通过。隔离构建使用完整合并快照，包含 Web 引用的设计令牌和交接脚本。未推送。

API 首次预检的六个监控账号均为离线，未发现受保护对象。预检后交付 8 合入 42f44568，协调器在执行切换前拒绝过期版本。已核对差异仅涉及组网文档与共享进度表。以 M1-08-REVIEW-DEPLOY 重新登记，不改组网服务。复核合入源码和构建资源，再按 API、Web 顺序独立切换，使用各自的实际基线。API 限 exception_review.py 单文件，保留在用版本其他差异。每次切换核对其他八个实例及录制器挂载。实际结果以续接交付的逐服务回执为准。

本批操作按完整任务编号和修订核对 16 笔不可比输出和 1 笔来源不可用。仅在原任务、账单和待核集合相符时使用现有 change_review 服务，整批在同一事务逐条检查。正式操作前后比较任务结果、尝试、调用与预留账本摘要，按任务中心筛选条件和已归档搜索回读。不得重跑或处理新任务。
