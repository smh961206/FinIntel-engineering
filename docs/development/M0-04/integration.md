# M0-04 与 M0-03/M0-05 集成事项

状态：M0-04 运行时包已完成；生产入口、认证和部署装配尚未修改，避免与 M0-03
共享文件冲突。

## M0-03 必须完成的装配

1. 将 M0-03 的 Pydantic Settings、数据库生命周期和 secret file 初始化结果传给
   `mount_runtime_routes()`。该函数要求显式传入 `require_session` 与
   `require_csrf`，不提供放行默认值。
2. 路由固定挂载在 `/api/v1` 下，路径与 `openapi.yaml` 一致：
   `/tasks`、`/tasks/{id}`、`/tasks/{id}/attempts`、`/tasks/{id}/cancel`、
   `/tasks/{id}/rerun`、`/snapshot`、`/stream`。
3. `require_session` 必须在资源查询与控制前执行。`require_csrf` 必须校验同源
   `X-CSRF-Token`；Router 已声明正式的 CSRF header 契约，但实际令牌验证归 M0-03。
4. 只安装一次 `install_runtime_exception_handlers()`，返回
   `application/problem+json`，并保留 `X-Request-ID`。
5. 启动检查顺序：DB readiness/migration check -> event epoch/水位 -> 启动
   `finintel.runtime.recovery_main` -> 启动 Scheduler -> 启动 Worker。数据库恢复或
   切换后必须先轮换 event epoch，再开放 SSE。
6. Scheduler 入口为 `python -m finintel.runtime.scheduler`，常规模式持续运行，也可
   使用 `--once` 做集成检查。Worker 入口为
   `python -m finintel.runtime.worker --queues ... --concurrency ...`。
7. `SnapshotService` 的 creators/live sessions/storage 聚合需要 M0-03 或后续业务
   模块注入。当前默认对 storage 明确返回 `not_configured`，不得解释为磁盘健康。

## M0-05 客户端事项

- FastAPI 生成 Route 的 operation ID、路径参数、控制头与 `openapi.yaml` 的
  M0-04 子集一致。正式 OAS 校验、客户端代码生成和 MSW 仍由 M0-05 完成。
- 客户端必须把 `event_id` 保持为十进制字符串；不要转换为 JavaScript Number。
- 收到无 `id` 的 `stream.reset` 后关闭旧 EventSource，重新请求 `/snapshot`，再以
  新 epoch/cursor 建立连接。
- 心跳 comment 不推进本地已应用游标；只有成功处理持久事件后才更新游标。

## 边界与冲突记录

- M0-04 未修改 `backend/src/finintel/main.py`、`compose.yaml`、`.env.example`、
  M0-03 认证模块或部署共享文件。
- 唯一触及的既有运行模块是 `backend/src/finintel/queue.py`：为 Procrastinate
  连接增加 `finintel,procrastinate,public` search path，避免官方 schema 触发器在
  未限定表名下失败。
- M0-04 使用既有 80 张业务表，没有新增任务表、没有第二套 DAG 状态表，也没有把
  Procrastinate 状态写入 `tasks.state`。
- Worker/Scheduler/Recovery 的 Compose 服务定义留给 M0-03 统一接入；在接入前，这些
  入口只能由集成测试或运维命令显式启动。
