# ADR-015 提案 · 持久化预请求预算守卫

- 状态：Archived proposal；已由用户批准并正式归档为 [ADR-015](../../../adr/ADR-015.md)
- 编号：ADR-015（ADR-014 已被并行 M0-02 占用）

> 2026-12-14 用户修订正式 ADR-015：平台采集不设请求预算和主机白名单。本提案保留为
> 初次预算守卫方案的历史记录，不应据此为 Stage B2/B3 新建额度或逐域名授权。
- 日期：2026-12-13，收敛更新 2026-12-14
- 范围：POC-03 阶段B1、平台采集、未来 AI/金融工具额度复用边界
- 关联：ARCH-17、28、38、49、54、60、61、76、77、78、80

## 背景

POC-03 阶段B的请求在响应事件发生后才计数。浏览器自动重定向、辅助遥测、失败重试和早期探针无法在统一预算下阻止，最终保守统计为 B站 777/300、抖音 574/300。历史超限证据必须保留，不能通过重新分类抹除。

## 候选

1. 进程内 semaphore：实现简单，但新 Context、新 Worker 或容器重启会重置，不采用。
2. 响应后计数：不能阻止第 301 次请求发出，不采用。
3. 单一受控出口代理：可统一约束所有协议和浏览器内部流量，但增加常驻网络组件与运维复杂度，当前 POC 不采用。
4. POC 使用 SQLite 事务账本 + Playwright/HTTP/媒体适配器：使用 `BEGIN IMMEDIATE` 在请求前原子预占，Service Worker、WebSocket、WebRTC 和 WebTransport 默认阻断。仅用于 POC 验证。
5. 正式产品使用现有 PostgreSQL 事务化预算账本：不新增 SQLite 业务数据库；预算、预留、提交、释放、撤销和审计事件与业务 Task/Attempt 同库事务边界。

## 原建议决策（已并入正式 ADR）

1. 正式采用 PostgreSQL 作为唯一业务预算和审计账本；POC SQLite 账本不得迁移为产品数据库。
2. 每次真实测试必须由用户显式创建独立授权记录；授权 ID、批准引用、目标 origin、有效期、请求通道上限和媒体字节上限缺一不可。
3. 每个外部请求在发出前完成授权范围、有效期、撤销状态、分类额度、总额度及频率检查；额度以持久化事务原子预占。
4. 业务 API、登录、页面导航、静态资源和媒体请求独立计数，同时受总请求上限及平台频率约束。
5. 所有失败尝试、自动或手工重试和重定向每一跳都建立新预留；失败不返还请求次数。
6. 隐藏自动重试必须显式关闭；跨 origin 重定向默认拒绝，禁止将 Cookie、Authorization 或其他凭证转发至新 origin。
7. 媒体下载在读取正文前检查 Content-Length；未知长度按有界 chunk 原子预留并停止在字节上限。Range 请求仍计入请求数和实际返回字节。
8. 未知分类、不支持的方法、越出允许 origin 的跳转和无法控制的网络通道默认拒绝。
9. Playwright 使用 `route.fetch(max_redirects=0, max_retries=0)` 逐跳预检后再 fulfill；禁用 Service Worker、Worker、WebRTC、WebTransport 和 beacon。媒体正文必须由独立预算下载器读取。
10. 新 Context 和 Worker 通过共享持久账本继承剩余额度；容器重启不创建新授权。
11. 授权撤销、过期或预算耗尽后阻止新请求；长媒体流按 chunk 检查状态并中止，浏览器相关任务在控制边界停止。
12. 账本不存在、损坏、锁定异常或策略不一致时 Fail Closed，不退回进程内计数。
13. 测试执行器不得自动创建、延期、扩容或恢复授权。

## 与正式 FinIntel 模块的关系

- 平台请求限频：阶段B2继续复用本守卫的请求预占和通道计数；平台自身 429/Retry-After 仍按 ARCH-17 处理，重试必须再次预占。
- AI 预算：费用预留应使用同一“预占、提交、释放、未知结果对账”语义，但金额使用 PostgreSQL `numeric`/Decimal，不使用 SQLite 浮点数。
- 金融工具预算：读取次数、查询点数及供应商配额可映射为不同 channel，仍须由 Tool Registry 做权限交集。
- 审计账本：正式实现应写入不可变审计字段和业务 Task/Attempt 关联；POC SQLite 账本只验证语义，不作为最终业务数据库。
- 并发与恢复：正式实现可用 PG 事务或在现有数据库上建立适配器；不提前引入 Redis 或新常驻服务。
- FFmpeg 与真实网络出口：正式 Recorder 不得让 FFmpeg 使用未登记的签名 URL 直接连接平台。启动前必须由预算账本授权媒体 origin、请求和字节额度，并通过受控出口或可审计代理约束连接；流式字节达到上限时终止子进程组。

## 影响

- 浏览器请求全部经过 Playwright route，静态资源也产生 Python 侧 forwarding 开销；真实性能需在阶段B2测量。
- 自动跟随重定向被禁用；平台若要求 POST 重定向或 WebRTC/WebSocket，将默认阻断，需单独评审受控出口。
- 跨 origin 重定向一律阻断是安全默认；若未来业务确需跨域，应另建 ADR 证明凭证隔离、目标校验和每跳预算。
- 预算表、授权记录和审计事件需要持久卷；本阶段不上正式迁移。

## 验证证据

- `poc/POC-03/finintel_poc03/budget_guard.py`
- `poc/POC-03/tests/test_budget_guard.py`
- `docs/development/poc/POC-03/evidence/stage-b1/`
- `scripts/poc03_stage_b1_budget_container_gate.sh`
- `docs/development/poc/POC-03/evidence/stage-b1-supplement/`

## 永久历史记录

阶段B真实请求超限 B站 `777/300`、抖音 `574/300` 必须永久保留。新守卫、重新分类或后续授权不得删除、覆盖或改写该历史失败。

## 重新评审条件

- 阶段B2发现 Playwright `route.fetch` 改变登录 Cookie、POST/跳转语义或造成不可接受性能。
- 任一平台依赖 Service Worker、WebRTC、WebTransport 或 WebSocket 才能合法采集。
- 正式 PostgreSQL 预算事务无法保证与 POC 等价的原子性和 Fail Closed 行为。
