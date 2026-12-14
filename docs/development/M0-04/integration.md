# M0-03/M0-04 正式集成说明

状态：完成。M0-04 已基于包含 M0-03 与 POC-03 Stage B1 的主线完成正式入口、
Compose 进程与安全边界集成；Fake Task/SSE/恢复全链路已通过真实 Nginx 和 PG17。

## 模块边界

- M0-03 的应用生命周期与配置上下文从 `finintel/runtime.py` 迁移为
  `finintel/app_runtime.py`，避免与 M0-04 的 `finintel/runtime/` 包发生 Python
  导入歧义。
- `finintel/runtime/` 只负责 Task/Attempt、Outbox、Procrastinate、DAG、Recovery、
  Domain Event 与 SSE；认证、Secret、配置优先级和部署生命周期继续属于
  `finintel.app_runtime`、`finintel.auth`、`finintel.config` 与 `finintel.secret_store`。
- `finintel.main` 在 FastAPI lifespan 中获得真实 `RuntimeContext` 后，先验证 recovery
  marker，再挂载 `/api/v1` Task/Snapshot/Stream Router。
- 未新增任务表或 Alembic Revision；Task 与 Procrastinate 仍严格分离。

## 安全注入

- 查询路由通过 `SessionService.require_active()` 验证 Server-side Session。
- 写路由使用 Session-bound `X-CSRF-Token`，并继续受 M0-03 的精确 Origin、Host 与
  禁止伪造 forwarding headers 中间件保护。
- `/stream` 建立期间每 0.5 秒重新验证 Session，不延长 idle deadline。Logout、撤销或
  自然过期后，已建立 SSE 连接由服务端终止。
- Session Token、CSRF 原值、数据库密码和 keyring 不进入日志或 SSE。

## 启动与恢复顺序

1. `db` healthy。
2. `migrate` 执行 Alembic 与 Procrastinate 官方迁移、角色授权和 schema 校验。
3. `recover` 执行 Lease、Dispatch、Dependency 扫描，读取 singleton Event epoch，并写入
   `settings.runtime.recovery` marker，包含 schema revision、82 张业务表、event epoch
   和 cursor。
4. API、Collector、Worker、Scheduler 仅在 `recover` 成功退出后启动。
5. API、Worker、Scheduler 启动时再次核对 recovery marker；epoch 变化后必须重新运行
   Recovery，否则 fail closed。
6. Web 仅等待 API healthy。

## 进程入口

- API：`uvicorn finintel.main:app`
- Worker：`python -m finintel.entrypoints.worker`
- Scheduler：`python -m finintel.entrypoints.scheduler`
- Recovery：`python -m finintel.entrypoints.recover`
- Collector：保持 M0-03 Fake 心跳入口，不访问真实平台。

Worker 使用真实 Procrastinate 3.12.0 和 M0-02 事务原语；Scheduler 执行依赖释放与
Outbox Dispatcher；Recovery 禁止自动重试未知外部副作用。三者写入 M0-03 心跳文件，
Compose healthcheck 校验 role、Fake 开关和 business runtime ready 状态。

## Fake E2E 控制面

为真实 HTTP E2E 增加仅在 `FININTEL_MODE=fake` 时挂载、且不进入产品 OpenAPI 的隐藏
测试路由：

- `POST /api/v1/fake/tasks`
- `POST /api/v1/fake/tasks/{id}/pause`
- `POST /api/v1/fake/tasks/{id}/resume`

它们同样要求 Session、CSRF 与精确 Origin。产品 Task 查询、取消、重跑仍使用正式
`openapi.yaml` 路径。该控制面不创建虚假业务资源，只驱动 `runtime.fake` Handler。

## SSE 与反向代理

- Nginx 对 `/api/v1/stream` 显式禁用 buffering、cache 与 gzip，使用 HTTP/1.1、
  `proxy_buffering off`、75 秒 read timeout，并返回 `X-Accel-Buffering: no`。
- 真实 E2E 首事件约 1 秒到达；`text/event-stream` 无 content-encoding。
- 断线后以持久化 Last-Event-ID 重放，不依赖连接内内存缓存。
- `cursor_expired`、`epoch_changed`、`cursor_ahead` 与 `schema_unsupported` 均通过
  无 id 的 `stream.reset` 通知客户端重新 Snapshot。
- 独立真实 PG17 套件还验证了慢连接不阻塞并发快客户端、Snapshot API 保持可用，以及
  Snapshot cursor 与事件提交水位一致。

## Snapshot 边界

当前 Snapshot 明确使用 `storage.state=not_available_in_m0_04`，Creator/Live Session
聚合在 M1 接入前返回空集合。该空集合只表示模块尚未接入，不表示实际业务为空或磁盘健康。

## M0-05 已完成事项

- 正式 OAS 校验、FastAPI 与 `openapi.yaml` 生成模型对比、TS 客户端生成均已由 M0-05 完成。
- 浏览器原生 EventSource、断线重连、Last-Event-ID 与 epoch reset 浏览器 E2E 已由
  M0-05 完成。
