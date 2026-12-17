# M1-01 · 授权会话与双平台自动绑定离线验证

2026-12-17。任务仍在实施中。依据 ADR-021、025、029、030、036 和本轮用户批准的 ADR-039～041。默认 Compose 使用 Fake，不会读取真实平台登录态。没有启动实际采集或录制。

## 已验证的路径

- CAP-01、AT-018、UI-035 部分覆盖。安装 UUID 存储在 settings。授权服务独占私有目录，启动时结束旧进程遗留的扫码会话，复验已保存的凭证。正常使用默认 60 秒租约，每次调用前校验平台、有效状态、记录 ID、密文摘要和单调时钟。复验和等待二维码不占用数据库事务。
- 两个管理器的 20 个并发请求共用一次扫码。超时、权限不足和平台状态未知不会自行签发租约。跨管理器取消、过期、复验失败和旧扫码结果晚到均不会替换有效凭证。专用数据库函数提交确认或撤销时同步写入审计和脱敏事件。故障注入拒绝事件写入后，原密文、会话、审计数量及游标均保持不变。
- 使用 FastAPI ASGI 测试客户端、真实 Unix socket、临时 PG17 与合成适配器验证登录、CSRF、幂等冲突、分页、二维码禁止缓存、确认、复用及撤销。测试中 API 和 Collector 在同一测试进程中。前端单独通过 MSW 验证正式授权面板与 Fake 控件隔离。
- DB-02、AT-031、AT-039～043 部分覆盖。账号存储层先确认平台身份，再提交账号并自动检查房间。B站只保存标准房间号，校验 UID。抖音先按数字 UID 判断状态，开播后按当场 ID 核验 reflow 与 sec_uid。长期标识不被空响应、网络错误或旧版本覆盖。切换直播平台在事务内完成，有未封存直播时拒绝切换。

## 变更入口

- 授权和租约位于 `backend/src/finintel/auth/{platform_credentials,platform_sessions,scan_sessions,channel,platform_api}.py`。角色与路由组装位于 `app_runtime.py`、`main.py`。合成适配器只在测试中提供。
- 账号服务和响应解析位于 `backend/src/finintel/collection/{accounts,rooms}.py`。Alembic 迁移、ORM、部署配置和版本检查同步更新。
- 授权契约位于 `openapi.yaml` 和 `tests/contracts/api-examples.json`。生成类型位于 `apps/web/src/api/schema.ts`，面板位于 `PlatformAuthStatus.tsx` 和 `AuthorizationActions.tsx`。

## 最终验证

下列命令均以 0 退出。各行给出执行目录。

| 目录 | 命令 | 结果 |
|---|---|---|
| 根目录 | `bash scripts/test_m101_db.sh` | 6 个集成测试通过，含升级拒绝、回滚、再升级、实际权限拒绝、受限函数故障回滚和已有绑定时禁止降级 |
| 根目录 | `backend/.venv/bin/python scripts/validate_runtime_contracts.py` | 16 个 DTO 样本通过，12 个静态场景未执行 |
| 根目录 | `backend/.venv/bin/python scripts/validate_openapi_official.py` | 113 条路径、115 个 Schema 通过 |
| backend | `.venv/bin/pytest -q -m 'not integration'` | 86 通过，39 未选，1 条 Starlette/httpx 弃用警告 |
| backend | `.venv/bin/ruff check src tests/test_config.py tests/test_room_binding.py tests/integration/test_collector_credentials.py alembic/versions/m101*` | 通过 |
| backend | `.venv/bin/mypy src tests/test_config.py tests/test_room_binding.py tests/integration/test_collector_credentials.py` | 98 个文件通过 |
| apps/web | `pnpm api:generate`、`pnpm api:check`、`pnpm typecheck`、`pnpm lint`、`pnpm test`、`pnpm build` | 22 项测试通过。主 JS 产物约 804 kB，触发 Vite 大包提示 |

## 迁移和回滚

仅临时数据库运行。继承 [专用登录角色](collector.md) 的初始化要求。当前版本为 `m101_0003`。旧抖音 room_id、字段不合法或重复活跃扫码会话会阻止升级，禁止猜测归属或删除旧行。降级到 `m101_0002` 删除受限函数，须同步回退应用。进一步降级若会丢失新绑定数据则拒绝执行。保留数据库、安装标识与平台密钥的配套备份。

## 未验收与下一步

- 默认运行入口仍是 Fake。离线测试显式注入 socket 和适配器，没有访问真实平台。尚需官方浏览器适配器、正式进程装配、博主管理 API 和页面、授权恢复 WAITING_AUTH 任务、完整 Compose 与浏览器端到端测试。
- API 幂等记录与跨进程回执分步落库。连接中断后缺失回执的同键请求会被拒绝，需要核对状态，不能假定操作已成功。正式交付前需完善异常回执恢复。
- 未执行真实账号跨容器复用、自然过期重登、备份恢复和真实采集。M1-01 尚未通过。按 backlog 依赖，M1-02 尚未开始。
