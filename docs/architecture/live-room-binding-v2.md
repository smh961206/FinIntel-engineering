# FinIntel · 直播间长期绑定实施规格 V2

- 日期：2026-12-14
- 状态：需求已接受；ADR-029 的 UID 状态优先链路已通过 POC 单目标真实录制，正式待实施
- 权威决策：ADR-025、ADR-026、ADR-027、ADR-029、ADR-030
- 取代：`live-room-binding.md` 中的人工填写、`MANUAL` 模式、B站短号及抖音
  `room_id` 长期绑定语义
- 实施任务：M1-01 房间绑定、M1-02 取流与会话

## 1. 标识语义

| 标识 | 平台 | 生命周期 | 用途 |
|---|---|---|---|
| `external_uid`/`mid` | B站 | 长期 | 博主身份和房间归属校验 |
| `room_id` | B站 | 长期 | 标准直播间号 |
| `sec_uid` | 抖音 | 长期 | 博主身份和 `web_rid` 解析键 |
| `platform_user_id` | 抖音 | 长期 | 数字主播 UID，直播状态轮询键 |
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
→ 保存 sec_uid，并从首方用户资料读取数字 platform_user_id
→ 使用 platform_user_id 查询当前直播状态
   ├─ 未开播：OFFLINE，web_rid 可空
   ├─ 状态未知：UNKNOWN，有限退避
   └─ 直播中：取得当前 provider_room_id
→ 使用 provider_room_id 调用首方 room reflow
→ 校验返回 room_id 与 owner.sec_uid
→ 保存 owner.web_rid，binding_state=VERIFIED
→ Chromium 打开 web_rid 对应直播间
→ 平台页面生成 web/enter 请求
→ 截取精确 web/enter JSON
→ 校验 owner.sec_uid == sec_uid
→ 校验 web/enter provider_room_id 与状态/reflow 一致
→ 确认 LIVE 和媒体候选
→ 将本次 provider_room_id 写入 LiveSession
```

- 不接受人工 `web_rid` 或直播间 URL。
- `webRid/web_rid` 是长期绑定值；`room_id/roomId/id_str` 不得替代。
- 账号身份以 `sec_uid` 和数字 `platform_user_id` 校验；缺少数字 UID 时不得开始状态轮询。
- 未开播时可以 `web_rid=null`、`binding_state=UNRESOLVED`，但账号仍可保存并轮询。
- 只有 UID 状态、reflow 房间 ID和 owner `sec_uid` 全部匹配后，才可写入/更新 `web_rid`。
- 状态或 reflow 失败不得清空或降级已有 `web_rid`。
- 只有直播响应的 owner `sec_uid` 明确不匹配时，才将长期绑定标记为 `INVALID`。
- 开播状态查询使用数字 UID，不得依赖主页是否展示直播入口。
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

`OFFLINE/LIVE/UNKNOWN` 是使用数字 UID 查询得到的平台状态，不与绑定状态混用。
`binding_state=VERIFIED` 可以与 `provider_state=OFFLINE/UNKNOWN` 同时存在。认证、网络、
限流、风控、状态字段缺失和 `reflow/web/enter` 失败均不得把已取得的 `web_rid` 清空。

抖音 `check_user_live_status` 的具体映射：

- `status_code=0`、`data` 为数组、至少一个有效 `user_live` 分组、所有分组和条目结构有效：
  - 目标数字 UID 缺失或 `live_status=0`：`OFFLINE`；
  - 目标数字 UID 的 `live_status=1`：必须提供有效 `provider_room_id`，进入 reflow；
- 空 `data`、部分或全部结构损坏、目标字段无效、网络、鉴权、风控或非零业务码：
  `UNKNOWN`；
- `OFFLINE/UNKNOWN` 不执行 reflow、不创建录制会话、不清空已有 `web_rid`。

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
| `platform_user_id` | 抖音数字主播 UID，非抖音必须为空 |
| `web_rid` | 抖音长期直播间标识，非抖音必须为空 |
| `room_binding_state` | 长期绑定状态 |
| `room_id_source` | `BILIBILI_PROFILE_API` / `DOUYIN_PROFILE` |
| `room_checked_at` | 最近自动检查 |
| `room_error_code` | 统一错误 |
| `room_binding_revision` | CAS 版本 |

约束：

```text
CHECK (platform = 'bilibili' OR room_id IS NULL)
CHECK (platform = 'douyin' OR platform_user_id IS NULL)
CHECK (platform = 'douyin' OR web_rid IS NULL)
```

不新增 `MANUAL`、人工候选、短号别名或用户编辑房间字段。ADR-039 已批准绑定增量，
`m101_0002` 已在临时 PG17 验证。真实平台与正式账号界面待验收。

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
  "live_status": "UNKNOWN",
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
- 抖音：直播状态查询参数中的数字 UID 必须等于账号 `platform_user_id`。
- 抖音：`web_rid` 对应 owner `sec_uid` 必须等于账号 `sec_uid`。
- 抖音取流前先按数字 UID 查询状态；状态为 LIVE 后由当次 `provider_room_id` 经首方
  reflow 解析/确认 `web_rid`，再访问 `web/enter`。
- UID 状态、reflow 和 `web/enter` 返回的 `provider_room_id` 必须属于同一场直播。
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
- 未开播时允许 `web_rid=null`，账号仍可通过数字 UID 轮询并返回 `OFFLINE`；
- 直播中必须先由 UID 状态取得当次 `provider_room_id`，再由 reflow 解析 `web_rid`；
- 正确取得 `web_rid` 后，即使后续状态查询超时，账号绑定仍保留 `web_rid`；
  平台状态单独记录为 `OFFLINE/UNKNOWN`。
- 取流路径必须先完成 UID 状态和 reflow 身份校验，再执行 `web/enter` 与媒体守卫。
- 自动解析失败保持 UNKNOWN/UNRESOLVED，并可通过有限任务重试。
