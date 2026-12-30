# M1-08 交付待核人工结案

## 调研与选择

2026-12-30 在 GitHub 检索 repo:prometheus/alertmanager silence Expire、repo:django/django admin delete_selected，比较同一场景下的限定对象、复核、撤销与失败保护。既有异常归档拒绝未知响应，不能用普通归档消除交付待核。

- Alertmanager v0.28.1 [按编号撤销静默](https://github.com/prometheus/alertmanager/blob/v0.28.1/silence/silence.go)和[不同状态的过期测试](https://github.com/prometheus/alertmanager/blob/v0.28.1/silence/silence_test.go)将提醒独立管理，已过期可重复操作，找不到则报错。[2025-03-07 发布记录](https://github.com/prometheus/alertmanager/blob/v0.28.1/CHANGELOG.md)有性能和故障修复。借鉴独立撤销，避免标签匹配误伤未来告警，无需引入 Go 服务和静默存储。
- Django 5.2.4 [管理动作](https://github.com/django/django/blob/5.2.4/django/contrib/admin/actions.py)和[选中项确认测试](https://github.com/django/django/blob/5.2.4/tests/admin_views/tests.py)通过选中主键、二次提交、权限与受保护对象检查约束批量变更。[版本记录](https://github.com/django/django/blob/5.2.4/docs/releases/5.2.4.txt)列有回归修复。借鉴确认范围，不采用删除语义或引入第二套 ORM 和管理站点。
- 仅验证上述版本，未核验最新维护及归档状态。两者均不处理本地费用凭据。沿用现有 FastAPI、PG 设置与审计、React 对话框，自行实现逐项校验，遇冲突停止，不复制代码或新增依赖。

## 实现和验收

UI-037 只在当前版本、已结束的直播、唯一失败尝试和唯一结束的调用、单笔上限核账与交付待核同时成立时给出结案标记。支持已隐藏场次的可见任务。沿用 PUT exception-review，显式传 manual_closure 模式、If-Match 和 CSRF。事务锁定目标任务后重验，写独立设置及审计。首页与任务中心共用关注查询，已人工结案单列，费用未决优先。原始重试限制、评测与交付核验保持。下播巡检本已跳过待核状态与辅助评测，无须切换消费者。

在独立树通过协调器执行，以下命令退出码均为 0。

- Ruff check 与 mypy 覆盖变更的 11 个 Python 文件。pytest 任务、评测、归档和 OpenAPI 256 项。初次统计列数检查发现新增列，同步预期并校验列名后通过。最终设计、ADR 关联和运行契约检查通过，文档测试 23 项。
- 保护检查无受保护对象。限额临时 PG17 的 test_task_delivery_pg、test_live_delivery_progress、test_notice_pipeline、test_live_progress_reuse_pg 共 15 项通过，含未结束拒绝、旧标记冲突、单项撤销、补交及新增费用未决优先。无生产迁移。
- pnpm api:check、变更文件 ESLint、pnpm build 通过。Vitest 任务、首页、评测、筛选和体验等 8 文件 216 项通过。合成接口 Chrome 在 390 和 1360 像素验证取消、键盘、批量提交三项、排除一项费用待核。未以真实登录态点击结案。
- 只发布 API 与 Web，保留在用服务的调度差异，按前版挂载回退。发布回执、正式库三笔业务服务操作和只读复核以协调器单独登记为准。操作只改变关注状态，保留原始失败、流水、尝试和调用，不启动付费任务。
