# M0-05 前端 Shell、类型化 API Client、Session 与 SSE Coordinator 实施报告

## 1. 结论

M0-05 已完成并通过 linux/arm64 本地 Fake Compose 范围的验收。交付包括正式 React
应用 Shell、设计令牌、12 个业务入口、类型化 OpenAPI 客户端、正式 Session、全局 SSE
Coordinator、总览与任务中心真实数据接入，以及真实浏览器 Playwright E2E。

未提前实现 M1、M2、M3、M4 业务；未调用真实平台、付费 AI 或金融数据供应商。

## 2. Git 基线与边界

- 推荐开发基线：`a097806f2d54257c1e0174931e4727ff1e9babaf`
- 实际开工 HEAD：`0df7081`，该提交已包含推荐基线及 M0-04 主线合并。
- 独立分支：`codex/m0-05-app-shell`
- 独立 worktree：`/Users/shenminghui/.codex/worktrees/m0-05-app-shell/FinIntel-engineering`
- 原工作树中的并行 POC-03 修改未覆盖、未 stash、未 reset。

## 3. 前端工程与设计系统

- 在 `apps/web` 接入 Tailwind CSS、shadcn/ui 风格基础组件、Lucide、React Router、
  TanStack Query、Zustand、Radix Dialog。
- 从 `docs/design/design-tokens.json` 继承 Light/Dark 语义颜色、字体、字号、间距、
  圆角、控件高度、表格行高和关键断点。
- 实现 Light、Dark、System 三主题；System 监听 `prefers-color-scheme`。
- 实现 56px 顶部栏、220/56px 可折叠侧栏、36px 应用标签、28px 状态栏和移动导航抽屉。
- 应用标签按路径键去重；主题、侧栏、标签持久化到 `finintel-layout-v1`，不保存 Cookie、
  CSRF、密码或业务敏感原文。
- 12 个业务入口全部可达：总览、实时直播、情报中心、内容中心、AI 研究助手、知识库、
  观点追踪、报告中心、博主管理、任务中心、提示词工程、系统设置。
- Cmd/Ctrl+K 打开全局搜索；当前仅搜索导航，并明确提示内容/知识库搜索 API 未接入。
- 统一实现 Loading、Table Skeleton、Empty、Error、Forbidden、Not Implemented 和 404 状态。

## 4. OpenAPI 3.1.1 与类型化 Client

- 使用独立验证器 `openapi-spec-validator 0.9.0` 验证正式 `openapi.yaml`：
  `PASS`，当前合并态为 111 paths、114 schemas。
- 使用 `openapi-typescript 7.13.0` 生成 `apps/web/src/api/schema.ts`。
- 由 `apps/web/scripts/generate-api.mjs` 同时生成 32 个 SSE topic 的类型、topic 常量和
  构建时预编译的 JSON Schema validator；`api:check` 在 CI/`make check` 中检查漂移。
- 类型化 Fetch Client 基于 `openapi-fetch`，统一解析 Problem Details，支持：
  `AbortSignal`、Cursor Pagination、`Idempotency-Key`、`ETag/If-Match` 入口、
  `401/403/409/412/422/429/503`、`Retry-After` 和 Request ID。
- 对 M0 已实现子集增加契约测试，并验证 Task/Attempt DTO 符合正式 OpenAPI。
- 合同修复：
  - 新增正式 `POST /tasks/{id}/pause` 与 `POST /tasks/{id}/resume`。
  - 将 Fake Task 创建纳入 OpenAPI，标注 `x-finintel-environment: fake`。
  - 保留 Session、CSRF、Idempotency 和 Host/Origin 安全要求。

## 5. 正式 Session

- 启动时调用 `GET /api/v1/session`，只将 CSRF token 保存在内存。
- 支持本地无密码 Session 和可选密码登录。
- Cookie 始终由 HttpOnly/SameSite Strict 服务端 Cookie 管理，前端不读取或持久化 Cookie。
- 实现认证过期、注销、撤销、重新认证、服务不可用和登录限流状态。
- `401` 时清理全部 Query Cache 并停止 SSE；重新获取 Session 后才允许恢复。
- 注销使用正式 CSRF 和 `Idempotency-Key`，成功后清理 Query Cache 与本地 SSE。
- 未使用 Mock 认证绕过正式后端。

## 6. SPA 全局 SSE Coordinator

- 顶层单一 Coordinator 建立一条全局 EventSource；内部应用标签切换不会增加连接。
- 先获取正式 Snapshot，使用字符串 `epoch`/`cursor` 建立连接。
- 32 个版本化 Domain Event 全部注册；事件 JSON 在浏览器侧由预编译 validator 校验，
  不使用 `unsafe-eval`，不放宽 CSP。
- event ID 全程作为十进制字符串比较，不使用 Number。
- 重复或早于已应用水位的事件被忽略；迟到且早于缓存更新时间的事件不覆盖新状态。
- TanStack Query 同时处理普通页和 InfiniteQuery `{pages}` 缓存；任务状态可局部更新，
  新任务通过精确前缀失效重新查询。
- 网关中断后浏览器原生 EventSource 发送 `Last-Event-ID`，最终 E2E 观察到 `147`，
  重放后任务行仍只有 1 条。
- `stream.reset` 后关闭旧连接、重新获取 Snapshot、以新 epoch 建立连接；
  测试确认新 epoch 只创建 1 个 EventSource。
- 注销、自然过期和撤销后 SSE 关闭且不再重连，直到重新认证。
- `research.delta` 不进入正式知识 Query Cache，不把 AI 草稿当正式版本。

## 7. 基础页面

### 7.1 总览

- 接入 `GET /health`、`GET /snapshot` 和任务列表。
- 展示正式系统状态、活动任务、实时连接、近期任务状态、健康组件和异常数。
- 直播、情报、知识库、预算等未接入数据明确显示不可用或未配置，不填虚假 0 或模拟统计。
- 明确标注 Fake 环境和当前页任务数量，不把当前页统计称为全库总量。

### 7.2 任务中心

- 支持游标分页、状态筛选、Task、Control、Attempt、Progress、更新时间与详情。
- 详情支持历史版本标识、原因、缺失输入、结果版本和 Attempt 错误码。
- 支持正式暂停、恢复、取消、重跑；重跑保留父任务并生成新 Task ID。
- Fake 模式才显示“创建 Fake 任务”和“运行 Fake AI Agent”及三场景选择，仍使用正式
  Session、CSRF 与幂等要求。
- 对象不存在显示 404 语义和返回任务中心入口，不无限加载。

### 7.3 其他模块

实时直播、情报、内容、研究、知识库、观点、报告、博主、提示词和设置均使用统一
“未接入当前 M0-05 交付”页面，不提前实施 M1-M4，不展示模拟业务成功。

## 8. 实际验证

| 检查 | 命令/工具 | 结果 |
|---|---|---|
| 离线总门禁 | `make check` | PASS；Python 45 passed/21 DB skipped；Web 9 passed |
| OpenAPI | `openapi-spec-validator 0.9.0` | PASS；OpenAPI 3.1.1，110 paths |
| 真实 Compose | `make test-compose` | PASS；M0-03/M0-04/M0-05 全链路 |
| 浏览器 E2E | Playwright 1.66.0 + Chromium headless shell 1255 | PASS |
| 供应链 | `make supply-chain` | PASS；pip-audit、pnpm audit、许可证、SBOM |
| 镜像构建 | `make images` | PASS；backend/collector/web/maintenance arm64 |
| 镜像 SBOM | `make image-sbom` | PASS；4 个 CycloneDX SBOM |
| 镜像扫描 | `make scan-images` | PASS；完整未过滤 SARIF |
| Security Gate | `make security-gate` | PASS；4 镜像 Critical/High = 0 |

最终 Security Gate：`proposed_exceptions=0`、`approved_exceptions_used=0`、
`vex_statements_applied=0`。

## 9. 浏览器 E2E 场景

真实 Nginx + PostgreSQL 17 + Procrastinate Worker + Docker Compose 下覆盖：

- 密码登录、页面刷新 Session 恢复、注销、自然过期、撤销及重新认证。
- HttpOnly Cookie 不下发到 JS；缺失 CSRF 返回 422；跨 Origin 返回 403。
- Light/Dark/System 主题、侧栏、标签和布局持久化。
- Cmd/Ctrl+K、键盘焦点与 Dialog。
- 12 个入口、未接入页面、API 503、空状态和 404。
- Fake Task 经正式 API → Outbox → Worker → Domain Event → 页面实时更新。
- 暂停、恢复、取消和重跑。
- 浏览器原生 EventSource、网关中断、`Last-Event-ID` 重放和重复任务行检查。
- `stream.reset(epoch_changed)`、Snapshot 恢复和单一新连接。
- Session 失效后停止 SSE。
- 1440、1024、390 宽度及 200% page scale。

人工截图复核发现并修复了移动端隐藏侧栏仍保留网格列导致主区被压缩的问题；
最终 390px 截图确认主内容按单列完整显示，1024px 与 200% 缩放也可读。

截图位于 `docs/development/M0-05/evidence/screenshots/`，机器结果见
`docs/development/M0-05/evidence/result.json`，完整过程见
`docs/development/M0-05/evidence/e2e.log`。

## 10. 验收映射

| ID | 结果 | 证据 |
|---|---|---|
| FLOW-09 | PASS | OpenAPI 验证、生成类型、`test_openapi_contract.py` |
| UI-001 | PASS | 1440/1024/390 Playwright 截图与无横滚检查 |
| UI-002 | PASS | Light/Dark/System、刷新持久化 |
| UI-003 | PASS | 路由键标签去重、布局恢复；同任务再次打开不重复 |
| UI-028 | PASS | Cmd/Ctrl+K、焦点测试、`prefers-reduced-motion` |
| UI-031 | PASS | 删除/不存在 Task 的 404 与返回入口 |
| UI-032 | PASS（M0-05 范围） | 200% 缩放、长中文、390 响应式；长金额等待 M4-04 |

结构化映射见 `acceptance-map.json`。

## 11. 迁移与回滚

- 无数据库迁移。
- 无新服务、Redis、K8s 或公网开放。
- 回滚可回退本分支提交；数据库仍为 `m003_0001`。
- OpenAPI 新增 pause/resume 和 Fake 环境标注；旧 Task 控制能力向后兼容。
- 前端生成的 schema 与事件 validator 可由脚本重建。

## 12. 未测与风险

- `linux/amd64` 构建、运行、扫描与浏览器 E2E：`NOT_TESTED`。
- 远程 GitHub Actions：`NOT_TESTED`。
- 72 小时运行：`NOT_TESTED`。
- UI-032 的长金额布局：当前无金额业务 UI/API，交由 M4-04。
- Playwright 1.66.0 使用显式路径运行预装 Chromium headless shell 1255；
  未下载 Playwright 期望的 1259。该差异需在远程 CI 按锁版本复验。
- Vite 对 774 KB（gzip 约 157 KB）的主 chunk 发出非阻断大小警告；主要来自
  CSP 安全的预编译 32-topic 事件校验器，后续可按路由/校验器拆包优化。
- M1-M4 业务接口、真实平台、真实 AI、真实金融数据均未调用。

## 13. 主线合并复验

2026-12-14 将 `codex/m0-05-app-shell` 合入包含后续 POC-03 收口的当前主线后，
重新执行了合并态检查：

| 检查 | 命令 | 结果 |
|---|---|---|
| 统一离线门禁 | `make check` | PASS；后端 45 passed / 21 个真实 PG 用例跳过，前端 9 passed；OpenAPI 官方校验、生成类型漂移、构建通过 |
| 真实 Compose 全链路 | `FININTEL_PLAYWRIGHT_CHROMIUM='<chromium-1255-path>' make test-compose` | PASS；PG17、迁移/恢复、Nginx、Session/CSRF、M0-04 SSE、M0-05 Playwright 全部通过 |

首次调用 `make test-compose` 时未传 Chromium 显式路径，Playwright 1.66 按缺省值
查找未安装的 headless shell 1259 并失败。使用 `environment.yaml` 已记录的 Chromium
1255 覆盖 `FININTEL_PLAYWRIGHT_CHROMIUM` 后复验通过；未下载替代浏览器，也未跳过
完整浏览器场景。本次复验刷新了浏览器证据、截图及 M0-03/M0-04 生成证据。

## 14. 实现审计整改

2026-12-14 对 M0-05 原文验收项再次审计后，补齐了此前门禁未覆盖的缺口：

- 注销仅在服务端确认成功后进入“已安全注销”。响应丢失或服务错误时重新查询正式
  Session；无法确认注销则保留当前认证状态、显示可理解告警并允许重试，不再产生
  假成功。
- 任务状态筛选同时进入 URL 和本地布局状态，刷新后恢复；应用标签按无查询串的路由
  去重并更新为当前工作区 URL，避免筛选切换产生重复标签。
- Health、Session、Login、Logout 在 FastAPI 中显式声明正式 operationId，并生成
  OpenAPI 3.1.1 的 `sessionCookie` security scheme；契约测试比较正式文档与运行
  路由的 operationId、安全要求、成功响应引用及 DTO 样本，覆盖此前缺失的 Session
  路由。
- 移动导航改为具备模态语义的 Radix 抽屉，支持焦点限制、Esc 关闭和焦点归还；抽屉内
  提供浅色、深色、跟随系统主题。应用标签补齐 roving tabindex、方向键/Home/End、
  Delete 关闭和关联 tabpanel。

验证结果：

- `make check`：PASS；后端 67 passed / 33 个真实 PG 用例按环境跳过，前端 11 passed；
  Ruff、mypy strict、ESLint、Prettier、TypeScript、Vite、OpenAPI 官方验证和生成类型
  漂移检查通过。
- `make test-compose`（Chromium 1255 显式路径）：PASS。新增浏览器断言确认筛选刷新
  恢复、Home 键切换标签、移动抽屉 Esc 回焦、手机主题切换，以及注销 503 时保留正式
  Session 且不显示假成功。

## 15. M0 最终联合 E2E 合并复验

2026-12-14 将 M0-02～M0-04 验收收口与最终浏览器→Fake Agent 测试移植到当前主线后，
再次完整执行 `make test-compose`，结果 PASS：

- 浏览器通过 Fake-only `POST /api/v1/fake/ai-tasks` 创建正式持久 Task 和 Attempt；
  请求继续经过 Session、CSRF、Idempotency、Outbox、Procrastinate、Worker、
  Lease/Fence、Prompt、Tool、预算、Ledger、DocumentVersion 与 SSE。
- `success` 场景达到 `SUCCESS`/`VALIDATED`，记录 2 次预算预留、2 条费用账本、
  3 个 Prompt 引用和 1 次工具调用，并明确 `real_supplier_spend=false`。
- `budget_exhausted` 场景停在 `WAITING_BUDGET`，不建立预算预留。
- `unknown_cost` 场景停在 `RETRY_WAITING`/`UNKNOWN_EXTERNAL`，保留 1 条 unknown 预留、
  0 条费用账本，不自动释放或重试。

最新机器结果见 `evidence/result.json`，截图包括
`evidence/screenshots/06-agent-runtime-success.png` 与
`evidence/screenshots/07-agent-budget-wait.png`。同次回归验证了全部既有 Session、SSE、
任务控制、响应式与安全场景，最终 `make check` 为后端 67 passed/33 skipped、前端
11 passed。
