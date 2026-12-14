# FinIntel · 正式平台登录态生命周期规格 V1.0

- 日期：2026-12-14
- 状态：需求已接受；正式实现未开始
- 权威决策：ADR-021、ADR-032
- 关联：ARCH-10、16、67、74、80；FR-01、AT-018、POC-03、M1-01、M2-01

## 1. 目标

正式系统对每个平台维护一份本地授权会话。登录一次后，后续直播监控、作品采集、链接导入、
详情获取和周期性复核都复用同一加密凭证；只有凭证不可用时才进入扫码。

“复用”不代表跳过授权检查。系统仍用官方身份/授权接口确认当前状态，但检查成功时不产生
二维码，也不要求用户交互。

## 2. 启动和任务流程

```mermaid
flowchart TD
  START[Collector 启动或平台任务开始] --> META[读取 active credential 元数据]
  META --> EXISTS{存在且未撤销?}
  EXISTS -- 否 --> AUTH[创建或复用 AuthSession]
  EXISTS -- 是 --> DECRYPT[Collector 专用通道解密 Storage State]
  DECRYPT --> CHECK[官方身份/授权检查]
  CHECK --> VALID{有效?}
  VALID -- 是 --> LEASE[发放短时 Session Lease]
  VALID -- 否/无法解密 --> AUTH
  AUTH --> QR[授权 UI 返回一次短时二维码]
  QR --> SCANNED{用户扫码并确认?}
  SCANNED -- 否 --> END[取消/过期/失败，不覆盖旧密文]
  SCANNED -- 是 --> VERIFY[官方复核新状态]
  VERIFY --> CAS[CAS 保存新密文]
  CAS --> LEASE
  LEASE --> TASK[Adapter 执行只读平台请求]
```

没有凭证时，API、Web、Worker 和数据库仍可启动；依赖该平台的任务进入 `WAITING_AUTH`。
不得让整个应用健康检查失败，也不得用假数据继续任务。

### 2.1 业务操作的授权前置

以下平台业务操作在产生目标平台网络请求、解析直播间、下载媒体、启动 FFmpeg 或写入
平台内容记录前，必须已经取得**对应平台**的 `VALID` 凭证元数据和短时 Session Lease：

| 业务操作 | 必须满足 | 未满足时的行为 |
|---|---|---|
| 绑定博主、解析平台身份和只读直播间 | 目标平台凭证有效 | 不允许绑定或解析成功；提示授权/重新扫码 |
| 监控直播、轮询直播间或数字 UID 状态 | 直播平台凭证有效 | 任务进入 `WAITING_AUTH` 或保持阻塞，不轮询平台 |
| 获取直播流、创建录制会话、启动 FFmpeg | 直播平台凭证有效且 Lease 有效 | 不取流、不创建新录制、不启动 FFmpeg |
| 监控作品、历史回溯、分页游标推进 | 作品所属平台凭证有效 | 不请求作品列表，游标不推进 |
| 下载视频或其他平台媒体 | 媒体所属平台凭证有效 | 不发下载请求，保存失败原因 |
| 获取图文、文章正文、图片及详情 | 内容所属平台凭证有效 | 不请求详情，不生成虚构正文或图片 |

- 两个平台凭证不能互相替代；一个博主同时绑定 B站和抖音时，每个平台操作分别检查自身授权。
- `MISSING / EXPIRED / UNREADABLE / REVOKED` 不得发起任何平台请求，也不得先取流再报授权错误。
- `UNKNOWN` 只保留上次状态并进行有限检查，不自动弹扫码、不把网络异常当作凭证失效；在重新确认有效前不得执行新平台请求。
- 权限不足 `PERMISSION_DENIED` 不触发重新扫码，也不判为过期；对应能力保持阻塞并显示原因。
- 已经合法开始的直播录制不因凭证元数据变为 `EXPIRED` 被强制切断；但新的状态查询、取流、重试和后续平台访问仍必须重新通过有效 Lease 门禁，无法合法取得时记录缺口并停止新请求。
- 阅读本地已保存的逐字稿、报告、图文正文和导出文件不要求平台授权；需要重新访问平台时再执行前置检查。

## 3. 凭证状态

| 状态 | 含义 | 是否可做平台请求 |
|---|---|---|
| `MISSING` | 元数据不存在或已本地撤销 | 否 |
| `VALID` | 最近官方检查成功 | 是，按短期 Lease 使用 |
| `EXPIRED` | 官方明确表示授权过期 | 否，等待扫码 |
| `UNREADABLE` | key 缺失、密文损坏或 AAD 不匹配 | 否，等待重新扫码 |
| `REVOKED` | 用户本地撤销 | 否 |
| `UNKNOWN` | 网络/平台故障导致本轮未确认 | 不默认扫码；保留上次状态 |

`UNKNOWN` 与 `EXPIRED` 必须分开。限流、超时、DNS 故障和 403 权限不足不得自动弹出登录。

## 4. 检查触发

- Collector 启动；
- 恢复 `WAITING_AUTH` 任务前；
- 新采集任务取得 Adapter Lease 前；
- 周期检查，建议 30 分钟且平台规则优先；
- Adapter 明确返回 401、平台登录失效码或缺少必要会话；
- 用户点击“检查连接”。

不在每次分页、图片下载或直播状态轮询时重复做完整身份检查。短期 Session Lease 绑定
credential id、密文哈希、平台、签发时间和最大 TTL；Lease 到期或使用者观察到鉴权错误后
重新调用会话管理器。

## 5. 扫码单飞

### 5.1 Collector 内

每个平台一个异步锁。锁内依次完成读取凭证、官方检查、决定是否扫码；网络和二维码等待期间
不持有数据库事务。

### 5.2 跨请求

创建 AuthSession 使用短事务：

1. 获取平台级 advisory transaction lock；
2. 将已过期的短时 AuthSession 标为 expired；
3. 查询当前 `pending/scanned` AuthSession；
4. 存在则复用，不存在则创建；
5. 提交并立即释放数据库锁。

Collector 进程内锁是单实例正常路径，数据库条件写入是跨进程兜底。不得用长时间数据库行锁
等待用户扫码。

## 6. AuthSession 与二维码

- 默认 TTL 300 秒；平台给更短期限时从平台；
- QR 只驻留 Collector 私有内存或私有 tmpfs，API 只向已认证本地用户返回图像；
- `Cache-Control: no-store`，禁止日志、SSE、备份、导出和普通事件；
- 页面刷新按 `auth_session_id` 获取同一状态和图像，不创建新会话；
- 平台二维码自然过期时，只有用户仍在授权页且会话未取消才允许重新生成；
- 用户取消、进程退出或 TTL 到期立即清理 QR/context；
- 成功后先官方复核，再 CAS 保存并发布不含秘密的 `auth.updated` 事件。

## 7. 加密和并发写

AAD 上下文：

```text
installation_id
credential_id
purpose = platform-storage-state
key_id
format_version
```

每次写入生成新 96-bit nonce。CAS 使用当前 active credential 的完整 ciphertext 字节作为
expected value；更新条件同时要求 `id` 匹配且 `revoked_at IS NULL`。

CAS 失败时：

1. 丢弃本次 QR 结果；
2. 重新读取 active credential；
3. 若其官方检查有效则使用该状态；
4. 若仍无效则允许一次新的单飞授权；
5. 不循环快速刷新二维码。

取消、超时、新状态复验失败或写库失败均保留旧 ciphertext。不得先删除旧凭证再保存新凭证。

## 8. 数据访问边界

| 角色 | credential 元数据 | ciphertext | platform key |
|---|---:|---:|---:|
| Web/API | 读 | 否 | 否 |
| Worker/Scheduler | 读状态 | 否 | 否 |
| 通用 app | 受控读 | 否 | 否 |
| Collector credential channel | 读 | 是，仅所需列 | 是 |
| Backup | 只读备份 | 是，密文 | 否 |

正式实施推荐新增 Collector 专用数据库角色，但必须提供迁移、grants、负向权限测试和部署
secret 隔离，并经用户审核。禁止直接为 `finintel_app` 增加 ciphertext SELECT/UPDATE。

## 9. API 与 UI

### 9.1 凭证

`GET /credentials` 返回：

- platform；
- masked display name；
- state；
- checked_at；
- reusable；
- requires_scan；
- safe error code。

永不返回 Cookie、localStorage、QR URL、ciphertext、nonce、key_id 或签名请求参数。

### 9.2 授权

- `POST /auth-sessions` 在已有有效 credential 时返回脱敏“已复用”结果，不创建二维码；
- 需要扫码时返回稳定 auth_session id；
- `GET /auth-sessions/{id}` 返回 pending/scanned/confirmed/expired/failed/cancelled；
- 重复 POST 在单飞窗口内返回同一 AuthSession；
- 成功后 `credential_id` 有值，客户端刷新凭证和等待任务。

正式 OpenAPI 字段必须在 M1-01 一并评审；本规格不宣称这些响应已实现。

### 9.3 页面行为

- App Shell 右下角状态栏提供全局平台授权状态入口，持续显示 B站与抖音的脱敏摘要；只有本地服务健康检查正常后才请求授权状态。点击后从右侧滑入面板，查看状态、最近检查时间、可复用性、是否需扫码和安全错误码。系统设置保留完整凭证管理。
- 未授权、已过期、凭据不可读或已撤销时，在对应平台卡片内显示扫码授权区域，扫码成功后隐藏二维码并恢复“已连接，正在复用本地授权”；状态未知时只提供检查重试，不自动弹二维码。
- 有效：显示“已连接 · 复用本地授权”，提供“检查”和“重新授权”；
- 检查中：不弹二维码；
- 缺失/过期：弹出二维码和倒计时；
- 网络错误：显示重试网络检查，不要求扫码；
- 权限不足：显示权限说明；
- 等待授权任务：显示阻塞原因，授权成功后恢复；
- 进行中的合法直播录制不被凭证状态页面强制停止。

## 10. 故障与恢复

| 故障 | 行为 |
|---|---|
| Collector 重启 | 从数据库重新读取密文，验证后继续，不重新扫码 |
| 容器重启 | 同上；QR 会话若在 Collector 内存中则标记 expired |
| 旧二维码结果晚到 | CAS 失败，丢弃 |
| keyring 缺失/错误 | `UNREADABLE`，要求扫码；不能破解 |
| DB 不可用 | 平台任务暂停，不创建无法持久化的“成功授权” |
| 网络错误 | `UNKNOWN`，保留 credential，有限退避后重试检查 |
| 平台 401 | `AUTH_EXPIRED`，创建单飞扫码会话 |
| 平台 403 | `PERMISSION_DENIED`，不误判为过期 |
| 用户撤销 | 可见状态撤销，停止新平台请求，保留审计 |

## 11. 测试门槛

### 11.1 单元/Fake

- 有效状态直接复用，零次扫码；
- 缺失、过期、不可解密分别进入一次授权；
- 网络/限流/权限错误不触发授权；
- 扫码失败、复验失败、CAS 冲突均保留旧密文；
- 20 并发任务只见一个 AuthSession 和一个二维码；
- 旧结果不能覆盖新结果；
- Lease 过期后重新检查；
- repr、日志、事件和异常不含秘密。

### 11.2 真实 PostgreSQL 17

- Collector 专用角色仅能访问所需 credential 列；
- API/Worker 对 ciphertext SELECT/UPDATE 被拒绝；
- 唯一 active credential 和 AuthSession 单飞约束；
- 事务外扫码期间没有长期 DB lock；
- 迁移升级、权限回滚和备份恢复。

### 11.3 真实平台

- B站、抖音各完成一次有效状态跨进程/容器复用；
- 独立可撤销测试身份完成一次过期、二维码恢复；
- 验证失败不误判下播；
- 不拿主账号执行破坏性撤销。
- `403 PERMISSION_DENIED` 只做离线契约和故障注入验收；业务不构造私有/受限目标，
  真实 403 不是通过门槛。

## 12. 实施顺序与当前阻塞

1. 完成 M0-05 OpenAPI 正式校验和 TS 生成基础设施（已通过）；
2. 收口 POC-03 剩余验收（已通过）；
3. 用户审核 Collector 专用数据库角色方案（当前阻塞项）；
4. 实施 M1-01 后端会话管理、AuthSession 单飞、API 契约与 UI；
5. M2-01 所有平台数据 Adapter 强制使用 Session Lease；
6. 真实平台复用和过期恢复验证。

当前以上正式实现均未开始；M1-01 的现存前置阻塞为 Collector 专用数据库角色方案安全审核，
不能标记 AT-018 或 M1-01 通过。
