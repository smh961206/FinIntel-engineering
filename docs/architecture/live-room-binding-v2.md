# FinIntel · 直播间长期绑定实施规格 V2

- 日期：2026-12-14
- 状态：需求已接受；ADR-027 的抖音两阶段顺序已完成 POC 离线实现，正式待实施
- 权威决策：ADR-025、ADR-027
- 取代：`live-room-binding.md` 中的人工填写、`MANUAL` 模式、B站短号及抖音
  `room_id` 长期绑定语义
- 实施任务：M1-01 房间绑定、M1-02 取流与会话

## 1. 标识语义

| 标识 | 平台 | 生命周期 | 用途 |
|---|---|---|---|
| `external_uid`/`mid` | B站 | 长期 | 博主身份和房间归属校验 |
| `room_id` | B站 | 长期 | 标准直播间号 |
| `sec_uid` | 抖音 | 长期 | 博主身份和 `web_rid` 解析键 |
| `web_rid` | 抖音 | 长期 | `live.douyin.com/<web_rid>` 直播间地址 |
| `provider_room_id` | 抖音 | 单次开播 | 平台直播响应中的会话房间 ID |
| `external_session_key` | 两平台 | 单次开播 | 可靠平台会话标识，可能为空 |

抖音 `provider_room_id` 不得写入账号长期 `web_rid`，不得作为下次直播查找键。

## 2. 绑定流程

### 2.1 B站

```text
添加 space.bilibili.com/<mid>
→ 解析平台账号身份
→ 读取空间资料和官方房间 API
→ 校验房间 UID == mid
→ 保存标准 room_id
```

- 不接受人工房间号或直播 URL。
- 不读取、保存或展示 `short_id`，不维护短号别名。
- 资料未提供房间候选时绑定为 `UNRESOLVED/UNKNOWN`，不阻塞账号保存。
- 房间存在但未开播：绑定 `VERIFIED`，直播状态 `OFFLINE`。

### 2.2 抖音

```text
添加 www.douyin.com/user/<sec_uid>
→ 授权浏览器打开主页
→ 阶段一：从首方用户资料响应或当前直播入口读取 web_rid
→ 保存 web_rid，binding_state=VERIFIED
→ 阶段二：Chromium 打开 web_rid 对应直播间
→ 平台页面生成 web/enter 请求
→ 截取精确 web/enter JSON
→ 校验 owner.sec_uid == sec_uid
→ 映射当前平台状态 LIVE/OFFLINE/UNKNOWN
→ 将本次 provider_room_id 写入 LiveSession
```

- 不接受人工 `web_rid` 或直播间 URL。
- `webRid/web_rid` 是长期绑定值；`room_id/roomId/id_str` 不得替代。
- 阶段一取得合法 `web_rid` 即完成绑定；阶段二失败不得清空或降级长期绑定。
- 主页没有 `web_rid` 时返回 `UNRESOLVED/UNKNOWN`，不得仅因“无直播入口”返回 `OFFLINE`。
- 只有直播响应的 owner `sec_uid` 明确不匹配时，才将长期绑定标记为 `INVALID`。
- 开播状态查询必须使用已保存的 `web_rid`，不得继续依赖主页直播入口是否存在。
- 自动解析可有限重试，但不以高频刷新规避平台限制。

## 3. 状态

```text
UNRESOLVED
RESOLVING
VERIFIED
UNKNOWN
INVALID
CONFLICT
```

| 状态 | 可否启动新录制 |
|---|---|
| `UNRESOLVED` | 否 |
| `RESOLVING` | 否 |
| `UNKNOWN` | 否 |
| `INVALID` | 否 |
| `CONFLICT` | 否 |
| `VERIFIED` | 仅平台状态 `LIVE` 时 |

`OFFLINE/LIVE/UNKNOWN` 是使用 `web_rid` 查询得到的平台状态，不与绑定状态混用。
`binding_state=VERIFIED` 可以与 `provider_state=OFFLINE/UNKNOWN` 同时存在。认证、网络、
限流、风控、页面未渲染和 `web/enter` 缺失均不得把已取得的 `web_rid` 清空。

## 4. 用户界面

- 添加账号后显示“正在自动解析直播间”。
- 成功时只读显示 B站 `room_id` 或抖音 `web_rid`、来源和检查时间。
- 失败时只提供“重试自动解析”和“查看错误”；没有手工房间号输入。
- 不允许用户直接编辑长期房间标识；身份或平台账号变化时重新添加/重新授权。
- `provider_room_id` 只出现在直播会话详情，不得显示为直播间长期地址。

## 5. 数据模型

`platform_accounts`：

| 字段 | 语义 |
|---|---|
| `room_id` | B站标准房间号，非 B站必须为空 |
| `web_rid` | 抖音长期直播间标识，非抖音必须为空 |
| `room_binding_state` | 长期绑定状态 |
| `room_id_source` | `BILIBILI_PROFILE_API` / `DOUYIN_PROFILE` |
| `room_checked_at` | 最近自动检查 |
| `room_error_code` | 统一错误 |
| `room_binding_revision` | CAS 版本 |

约束：

```text
CHECK (platform = 'bilibili' OR room_id IS NULL)
CHECK (platform = 'douyin' OR web_rid IS NULL)
```

不新增 `MANUAL`、人工候选、短号别名或用户编辑房间字段。当前没有正式数据库迁移；
M1-01 必须先评审 Alembic 增量和旧数据迁移。

`live_sessions`：

- `room_id`：当次会话搜索/审计键，可为 B站标准房间号或抖音 `web_rid`；
- `provider_room_id`：抖音单次 `room_id`；
- `external_session_key`：平台可靠会话 ID。

## 6. API

`Account` 响应：

```json
{
  "room_id": "545068",
  "web_rid": null,
  "room_binding_state": "VERIFIED",
  "room_id_source": "BILIBILI_PROFILE_API",
  "room_checked_at": "2026-12-14T00:00:00Z",
  "room_binding_revision": 2
}
```

仅提供自动刷新：

```http
POST /api/v1/accounts/{account_id}/room-binding/refresh
If-Match: "account-revision-2"
Idempotency-Key: room-binding-refresh-...
```

无人工房间号 PATCH；不得新增 `input`、`mode=MANUAL` 或 `reset_to_auto`。

## 7. 取流守卫

- B站：标准 `room_id` 对应房间 UID 必须等于账号 `mid`。
- 抖音：`web_rid` 对应 owner `sec_uid` 必须等于账号 `sec_uid`。
- 抖音取流前先从账号绑定读取 `web_rid`，再访问该地址查询状态；不得从主页是否展示
  “直播中”入口推断开播或下播。
- 抖音每次请求都从响应重新取得 `provider_room_id`，并与当前 `web_rid`、`sec_uid` 一起
  记录到直播会话。
- B站通过授权 BrowserContext 请求官方直播 API；抖音通过授权页面响应拦截
  `web/enter`，两者均不解析直播 DOM。
- 未绑定、UNKNOWN、TARGET_MISMATCH、NOT_LIVE、锁定/加密或媒体不可用时不得启动 FFmpeg。

## 8. 验收

- 无人工房间号 UI/API/CLI。
- B站不产生短号别名和 `short_id` 业务字段。
- 抖音同 `sec_uid` 跨不同 `provider_room_id` 仍解析长期 `web_rid`。
- 抖音响应只有 `room_id`、没有 `web_rid` 时不得把 `room_id` 当长期地址。
- 正确取得 `web_rid` 后，即使房间未开播或状态查询超时，账号绑定仍保留 `web_rid`；
  平台状态单独记录为 `OFFLINE/UNKNOWN`。
- 取流路径必须先读取已保存 `web_rid`，再执行 `web/enter` 状态与媒体守卫。
- 自动解析失败保持 UNKNOWN/UNRESOLVED，并可通过有限任务重试。
