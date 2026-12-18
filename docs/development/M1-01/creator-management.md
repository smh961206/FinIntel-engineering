# M1-01 · 本地博主管理验收

2026-12-17，按 PRD AT-029、AT-031、UI 7.9、UI-033～035 和 ADR-021、025、029、030、039～041 实施。仅覆盖本地档案与已有账号配置。真实平台接入和 M1-01 整体验收仍在进行中。

## 2026-12-18 删改与历史归属

本节更新下方旧验收范围，按 [ADR-061](../../adr/ADR-061.md) 和 UI 7.9 实现。列表与详情只展示基础信息和设置，直播状态由监控页展示。详情保留原更名入口，新增归档、解绑及同平台换绑。功能测试使用模拟数据。部署记录见下文。

- 接口与契约涉及根目录 openapi.yaml、tests/contracts/api-examples.json、scripts/validate_runtime_contracts.py 和生成的 apps/web/src/api/schema.ts。
- 后端涉及 collection 下的 creator_api、creator_models、accounts、binding，auth/avatars、db/models/collection、db/maintenance、app_runtime、Alembic m101_0004、版本探针脚本及 test_collector_credentials.py。
- 前端涉及 api/creators、sse/queryBridge、CreatorsPage 及其测试、CreatorManagement、CreatorPlatform、CreatorBinding 和 creatorConfig。
- 验收覆盖取消、确认、输入校验、请求重试、版本冲突、令牌校验、未封存保护、身份核验失败、重复归属事务回滚、历史直播归属、重新绑定及已归档记录拒绝修改。

以下命令最终退出码均为 0，平台请求使用模拟数据。

- 仓库根目录执行 `backend/.venv/bin/python scripts/validate_runtime_contracts.py` 和 `bash scripts/test_m101_db.sh`。35 个契约样本、独立 PG17 的 10 项集成测试、空库降级再升级及有归档时降级保护通过。
- backend 下执行 `.venv/bin/python -m pytest -q tests/test_{database_metadata,openapi_contract,runtime_contracts,room_binding,session_api,fake_credentials_api,live_maintenance}.py`，41 项通过。变更的后端模块、集成测试、迁移与契约脚本通过 Ruff。默认环境缺少浏览器类型依赖，改用 `uv run --offline --isolated --frozen --extra browser mypy src` 检查 167 个源文件通过。
- apps/web 下执行 `pnpm api:check`、变更源码的 ESLint、`pnpm exec vitest run src/pages/CreatorsPage.test.tsx src/sse src/pages/LivePage.test.tsx`（28 项）和 `pnpm build --outDir "$D/build"`。D 为临时目录。使用临时 Playwright 脚本和 Chrome 沙箱，拦截全部请求，检查 320、390、640、768、820、1024、1360 像素的列表、详情、三个弹窗、取消、房间编辑和核验交互。
- 功能测试未使用真实平台或演示库，未执行全仓回归。下一步可在隔离环境验证双窗口并发修改。

## 2026-12-18 本机重新部署

用户后续明确要求重新部署。保留 finintel-demo 原有数据卷、密钥、密码和局域网配置。deploy/auth-local.compose.yaml 为 migrate、recover、worker、scheduler 同步挂载只读源码，migrate 同时挂载 Alembic 目录及配置。后续改动本地源码应同步核对服务版本。

- 迁移前无活动直播、扫码或未完成任务。私有备份位于 `/private/tmp/finintel-experience/data/backups/pre-m101_0004.1zPZS0`，pg_dump -Fc、pg_restore -l 和 pg_restore --file=/dev/null 退出 0，未实际还原。临时路径不能替代长期备份。
- 沿用原 Compose 四份配置，依次 stop api worker scheduler collector、run --rm --no-deps --pull never -T migrate、同参数 recover、up -d --pull never --no-build --no-deps --wait worker scheduler collector api，退出 0。m101_0003 升到 m101_0004，82 张业务表及队列权限检查通过。归档后禁止直接降级。
- Web 保留旧资源，原子切换入口至 index-C3_rFLMj.js。原入口副本位于 `/private/tmp/header-refresh.MTFOYI/old-index.html`。本机及原局域网的 /creators 与 JS 内容匹配新构建，健康接口返回 ok 和新版本，七个服务健康。迁移前后均为 3 位博主、4 个绑定、3 个直播监控、4 个作品监控。未在实际账号上试删、试换绑或主动核验。
- `node /private/tmp/header-refresh.MTFOYI/check.cjs deployed C3_rFLMj` 使用部署后的静态资源和模拟业务接口，在七种宽度复核列表、详情及操作弹窗。

## 2026-12-17 原验收范围

- `/creators` 按博主分页，展示已绑定账号数、直播平台、各平台作品开关、最近检查和异常。新增档案不会启动历史回溯或录制。响应丢失后，未改名的重试复用同一个幂等键。同名档案不会自动合并。
- `/creators/:id` 支持更名、启用和停用。保留已有账号，切换直播平台只影响一个博主，作品监控按账号独立设置。未封存的直播会阻止停用和切换。平台标识只读，后续已接入[最近检查状态](live-status.md)，没有检查时间时显示暂未检查。
- 使用现有资源版本、幂等、审计和事件表。版本检查与修改在博主行锁内完成。创建命令和回执同事务，冲突返回 409，缺少 If-Match 返回 400，过期返回 412。快照及列表、详情共用查询，creator.updated 通知页面刷新。编辑草稿保留原版本。
- 账号样本仅在隔离 PG17 或 MSW 中构造。没有开放未核验账号写入，没有调用平台或读取真实密钥。新档案可以先保存，暂不支持从页面发起真实绑定、手动回溯或启动录制。

## 变更入口

- 契约涉及 openapi.yaml、tests/contracts/api-examples.json 和生成的 apps/web/src/api/schema.ts。
- 后端涉及 backend/src/finintel 下 collection/{accounts,creator_api,creator_models,creator_query}.py、main.py 和 runtime/snapshot.py。集成验证位于 backend/tests/integration/test_collector_credentials.py。
- 前端涉及 apps/web/src 下 api/creators.ts、appRouter.tsx、pages/CreatorsPage.tsx、pages/CreatorsPage.test.tsx、sse/queryBridge.ts。浏览器演练位于 scripts/test_m101_db.sh 和 scripts/m101_creator_browser.py。

## 验收记录

下列最终命令均退出 0。首次类型生成发现 GET 详情重复声明 ETag，已合并；修正类型标注、前端拼接和格式后重跑。离线浏览器依赖通过已授权的本地 uv 缓存加载。

| 目录 | 命令 | 结果 |
|---|---|---|
| 根目录 | `backend/.venv/bin/python scripts/validate_runtime_contracts.py`、`backend/.venv/bin/python scripts/validate_openapi_official.py` | 22 个 DTO 样本，113 条路径、115 个 Schema。静态清单中 12 个计划场景未执行 |
| backend | `.venv/bin/ruff check src tests`、`.venv/bin/ruff format --check src/finintel/collection src/finintel/main.py src/finintel/runtime/snapshot.py tests/integration/test_collector_credentials.py`、`.venv/bin/mypy src tests` | 通过 |
| backend | `.venv/bin/pytest -q -m 'not integration'` | 103 通过，44 未选中，Starlette TestClient 弃用提示一条 |
| apps/web | `pnpm api:generate`、`pnpm api:check`、`pnpm typecheck`、`pnpm lint`、`pnpm test`、`pnpm build` | 26 通过，包含响应丢失重试、双平台展示、独立监控。Vite 提示主 JS 包约 813 kB |
| backend | `uv run --offline --isolated --frozen --extra browser mypy ../scripts/m101_creator_browser.py` | 浏览器脚本类型通过 |
| 根目录 | `M101_BROWSER=1 bash scripts/test_m101_db.sh` | 临时 PG17 集成 7 项通过，含并发重复创建、同版本并发修改、账号归属、分页、直播切换、独立作品开关与快照。另以开启沙箱的 Chrome 访问本地构建产物和 FastAPI，双标签页验证新增、更名、旧版本拒绝且草稿保留、停用和刷新回读 |

运行浏览器演练前先在 apps/web 执行 pnpm build。浏览器使用临时服务和合成密钥，未更新常驻演示实例。没有新增数据库迁移。回退时同步撤回前后端和接口变更，保留档案、版本、审计及幂等记录。

下一步按 ADR-040 明确受限通道的账号身份核验与自动刷新契约，补充中断恢复，再接入官方浏览器适配器。真实账号、过期重登、跨进程回执和 WAITING_AUTH 恢复仍需单独验证。

## 设计校验范围

以 HEAD 7f86a5e 叠加本轮 M1-01 源码、文档与对应进度段落，隔离运行 `backend/.venv/bin/python scripts/validate_final_design.py` 退出 0。包含并行工作区全部改动的源码副本同一命令退出 1，POC-07 的 ADR-046 缺少校验器要求的独立状态行。未改动该并行任务或放宽校验条件。
