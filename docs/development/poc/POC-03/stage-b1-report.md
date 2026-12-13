# POC-03 Stage B1 请求预算守卫实施报告

- 任务：POC-03 Stage B1
- 任务基线：`ade2f6b`
- 提交前 HEAD：`4b56806`（并行 POC-03 用户补充证据、M0-01/M0-02 已提交）
- 日期：2026-12-13
- 状态：离线门禁 PASS；POC-03 整体仍为 IN_PROGRESS
- 真实平台访问：无
- 付费接口调用：无
- 关联：ARCH-17、28、38、49、54、60、61、76、77、78、80
- 正式 ADR：[ADR-015](../../../adr/ADR-015.md)
- 历史提案：[adr-015-proposal.md](adr-015-proposal.md)

> 2026-12-14 用户修订 ADR-015：平台采集不设请求预算和主机白名单。本报告及其
> `evidence/stage-b1*` 只作为历史实现和离线故障注入证据保留，不是当前 Stage B2/B3
> 的运行门槛。

## 1. 结论

Request Budget Guard 候选组件已实现，并在本地 HTTP 服务、合成页面及真实容器重启场景完成验证。所有请求在发出前通过持久 SQLite 账本原子预留；第301次、并发最后额度、失败重试、逐跳重定向、过期、撤销、媒体字节和存储故障均按预期阻断。

本次结论只关闭“预算守卫离线实现”门禁：

- 历史 Stage B 请求预算 FAIL 保持不变：B站 `777/300`、抖音 `574/300`。
- 未访问 B站、抖音或任何外部平台。
- POC-03 不得标记 PASSED。
- Stage B2/B3 必须取得一份新的共同授权信封，原授权不延续。

补充门禁进一步验证了隐藏自动重试、逐跳重定向、跨域凭证隔离、浏览器后台网络、
FFmpeg 直接连接缺失、Range、并发媒体、累计字节和在途撤销/过期。详情见
`evidence/stage-b1-supplement/checks.md`。

## 2. 实现

### 核心账本

`finintel_poc03.budget_guard.SQLiteBudgetLedger`：

- 授权记录包含 authorization ID、批准引用、允许 origin、有效期、总请求和各通道额度。
- 使用 `BEGIN IMMEDIATE` 在同一事务内检查授权范围/状态/额度并增加预留。
- 请求次数在传输前增加；失败请求不返还，重试和重定向每跳分别预留。
- 新进程、Context 和容器读取同一持久账本，不重置额度。
- 账本不存在、损坏或事务异常时返回 `storage_failure` 并停止。

### 请求通道

- Playwright：`guarded_browser_context` 使用 `route.fetch(max_redirects=0)` 逐跳检查后 fulfill；首个请求和每个重定向跳均先预留。
- Playwright APIRequestContext：`BudgetedPlaywrightApiClient` 预检后请求，并手动处理重定向。
- HTTP Client：`BudgetedHttpClient` 禁用环境代理和自动重定向；每次 attempt、每个重定向跳均独立预留。
- 媒体下载：`BudgetedMediaDownloader` 在正文读取前检查 Content-Length；未知长度按 chunk 预占，达到上限立即关闭 Guard。
- 媒体资源禁止由浏览器下载正文，必须通过独立预算下载器。

### 浏览器旁路控制

- Service Worker：Context `service_workers="block"`，并令 `navigator.serviceWorker` 不可用。
- Worker/SharedWorker/WebTransport/RTCPeerConnection：初始化时禁用。
- `navigator.sendBeacon`：禁用。
- WebSocket：`route_web_socket` 在连接前关闭。
- 弹窗和 iframe：继承同一 BrowserContext route。
- Chromium 启动参数关闭后台网络、组件更新、Network Prediction、Preconnect、Prerender 和 Sync。

### 授权控制

- `budget_cli.py` 只能显式创建、查看或撤销授权，不会延期或扩容。
- `poc03_stage_b_run.sh` 要求 `POC03_AUTHORIZATION_ID`；缺失时退出2，不创建账本或启动容器。
- 未知请求分类、未知方法、越出 origin 和无法控制的通道默认拒绝。

## 3. 验证结果

| 门禁 | 结果 |
|---|---|
| Ruff | PASS |
| Ruff format | PASS |
| mypy strict | PASS |
| 基线 Host pytest | 42 passed、3 skipped、11 subtests passed |
| 基线 `network=none` 容器 pytest | 45 passed、11 subtests passed |
| 补充门禁 Host pytest | 53 passed、5 skipped、15 subtests passed |
| 补充门禁 `network=none` 容器 pytest | 58 passed、15 subtests passed |
| 补充门禁镜像 High/Critical | 0 |
| 第301次请求到达服务器 | 0 |
| 299已消耗后的16路并发 | 1 allowed、15 denied |
| 跨容器重启 | 300实际命中、1 allowed、15 denied |
| 遗留容器/网络 | 0 |
| 原有离线契约 | 干净 `4b56806` worktree叠加B1后PASS；当前共享工作树受并行M0-03未提交secret结构影响 |

完整逐项结果见 `evidence/stage-b1/fault-injection-matrix.md` 和 `evidence/stage-b1/test-summary.json`。

## 4. 安全与清理

- 测试只访问 `127.0.0.1` 本地 HTTP 服务或 Docker `--internal` 本地网络。
- 未读取、记录或输出真实 Cookie、二维码、密钥或签名 URL。
- 错误和证据中不保留目标 URL/query，只保留 host 和 SHA-256 指纹。
- 环境代理被禁用，TLS 校验没有关闭。
- 本地服务器容器、Worker 容器和内部网络均由脚本清理。
- 最终镜像以 UID/GID 10001、只读根、`cap-drop=ALL`、`no-new-privileges` 和 Chromium sandbox 运行。
- 基线镜像 digest：`sha256:ca543b4db13132a9dc3eb420ccec4dd6786c518f86e8e56a0647828b4960a720`。
- 补充门禁镜像 digest：`sha256:7105206aa0e490218bbc0729cab3306e24aad8e28f8a0c5bc9132744534c89f3`。

## 5. 限制

- Playwright `route.fetch` 会在 Python 侧缓冲非媒体响应；真实平台页面性能将在 Stage B2 测量。
- 浏览器媒体正文被阻断，只验证了独立媒体下载边界，尚未验证真实 HLS/FLV。
- POST 重定向、WebSocket、WebRTC 或 WebTransport 若成为平台必需通道，将默认阻断，需单独评审受控出口。
- SQLite 是 POC 账本，不是正式业务数据库或审计账本；正式实现需映射到 PostgreSQL、Task/Attempt 和不可变审计。
- 本阶段未验证真实平台、真实授权失效、AMD64 或长期运行。

## 6. 后续

- Stage B2/B3 计划：[stage-b2-b3-plan.md](stage-b2-b3-plan.md)
- 新授权清单：[real-authorization-checklist-stage-b2-b3.md](real-authorization-checklist-stage-b2-b3.md)
- 当前共同授权：`poc03-common-20261214-01`，有效截止
  `2026-12-14T06:24:08+08:00`
