# FinIntel · 直播间长期绑定实施规格 V2

- [M1-01 授权和绑定](../development/M1-01/acceptance-20261218.md)已按批准范围通过，M1-02 仍在验收。绑定依据 ADR-025、[ADR-029](../adr/ADR-029.md)、[ADR-030](../adr/ADR-030.md)、ADR-058。发现与取流另见 ADR-026、027、086、102、131、149。
- [旧规格](../history/live-room-binding.md)的自由覆盖、短号与长期标识语义已被本版取代。现行手填只适用于未核验账号。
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

按 ADR-058，以下顺序适用于 M1-01 绑定与重查。首次绑定仍须核验空间账号身份。下表只描述房间查询，主动刷新平台资料独立执行。

| 已有数据 | 查询顺序 | 处理结果 |
|---|---|---|
| 已核验的标准 `room_id` | 直接查房间，不读空间 | 每轮核对房间号及主播 UID，更新开播状态。用户修改和重查入口保持锁定 |
| `MANUAL` 手填号 | “重新查询”直接查手填号，不要求空间返回直播间 | 核验成功后按当前版本原子写入官方标准号、切换自动来源并标记 `VERIFIED`。即使号码相同也锁定。失败保留手填值、可编辑和可重查状态 |
| 无房间号 | 按 `mid` 读空间资料，从 `data.live_room.roomid` 取候选，有候选再查房间 | 无候选时保留账号，允许补录标准号或同平台直播间直链，开播状态为 `UNKNOWN` |

通过有效授权与租约检查后，由 B站授权浏览器请求 `GET https://api.live.bilibili.com/room/v1/Room/get_info?room_id={候选号}`。不读取、保存或展示 `short_id`，不维护短号别名。

1. 要求 `code=0`、`data.room_id` 为有效标准号、`data.uid` 等于绑定的 `mid`。已核验房间还须与已存标准号一致。归属不符时标记异常，不采信该房间的开播结果。迟到响应不得覆盖用户新修改。
2. 归属通过后独立判定 `data.live_status`。1 为 `LIVE`，0 和 2（轮播）为 `OFFLINE`，缺失或其他值为 `UNKNOWN`。未开播也能完成房间绑定。
3. 授权失效、网络错误、限流、响应异常或归属核验失败时，保留原号，状态为 `UNKNOWN`，不得据此判定下播或启动录制。持续监听遵守平台限频及退避要求。
4. 取流仍按 ADR-026 调用 `getRoomPlayInfo` 并执行第 7 节守卫。手填、缓存或一次开播检查均不能代替取流前核验。

持续检查走[直播轮询](../../backend/src/finintel/collection/live_poll.py)。已绑定房间优先探测播放信息，慢响应或临时故障时可补查房间信息。两路均核对房间与 UID，已取得的冲突结果不能直接用作下播确认。

### 2.2 抖音

以下是首次发现长期房间时的 UID 链路，后半段演示授权浏览器取流。实际传输方式还包括受控直连。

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
→ 校验 data.user 或房间 owner 至少一处提供目标 sec_uid，所有非空 sec_uid 和 web_rid 均须匹配
→ 校验 web/enter provider_room_id 与状态/reflow 一致
→ 确认 LIVE 和媒体候选
→ 将本次 provider_room_id 写入 LiveSession
```

- 未自动解析时可补录长期 `web_rid` 或 live.douyin.com 直链。
- `webRid/web_rid` 是长期绑定值；`room_id/roomId/id_str` 不得替代。
- 数字 UID 发现依赖 `platform_user_id`，不能用房间号代替。
- 未开播时可以 `web_rid=null`、`binding_state=UNRESOLVED`，但账号仍可保存并轮询。
- 只有 UID 状态、reflow 房间 ID和 owner `sec_uid` 全部匹配后，才可写入/更新 `web_rid`。
- 已核验 `web_rid` 且有可用入口时，[每轮优先查询 web/enter](../../backend/src/finintel/collection/live_poll.py)，包括正在跟踪的场次。响应慢时可并行查数字 UID。已核实当前场次的 LIVE 可直接交接，旧场、换场或身份不一致须独立复核。
- 旧房间离线或探测失败时，仍利用可用的 UID 与 reflow 独立发现当前场次和新地址。已绑定房间未确认而 UID 离线时，保持 UNKNOWN，继续复查。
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

`OFFLINE/LIVE/UNKNOWN` 表示开播状态。B站按房间查询，抖音按上述长期房间与 UID 两条路径发现，均与绑定状态分开记录。
`binding_state=VERIFIED` 可以与 `provider_state=OFFLINE/UNKNOWN` 同时存在。认证、网络、
限流、风控、状态字段缺失和 `reflow/web/enter` 失败均不得把已取得的 `web_rid` 清空。

以下仅为抖音 `check_user_live_status` 单路结果映射，最终状态还需综合房间证据。

- `status_code=0`、`data` 为数组、至少一个有效 `user_live` 分组、所有分组和条目结构有效：
  - 目标数字 UID 缺失或 `live_status=0`：`OFFLINE`；
  - 目标数字 UID 的 `live_status=1`：必须提供有效 `provider_room_id`，进入 reflow；
- 空 `data`、部分或全部结构损坏、目标字段无效、网络、鉴权、风控或非零业务码：
  `UNKNOWN`；
- `OFFLINE/UNKNOWN` 不执行 reflow、不创建录制会话、不清空已有 `web_rid`。

## 4. 用户界面

- 添加账号后显示“正在自动解析直播间”。
- 成功时只读显示 B站 `room_id` 或抖音 `web_rid`、来源和检查时间。
- 未解析时可手动添加或重试。手填后显示待核验，可修改或重新查询。
- 经归属校验的自动结果替换手填值后禁止用户重查或编辑。身份或平台账号变化时重新添加/重新授权。
- `provider_room_id` 只出现在直播会话详情，不得显示为直播间长期地址。

## 5. 数据模型

`platform_accounts`：

| 字段 | 语义 |
|---|---|
| `room_id` | B站标准房间号，非 B站必须为空 |
| `platform_user_id` | 抖音数字主播 UID，非抖音必须为空 |
| `web_rid` | 抖音长期直播间标识，非抖音必须为空 |
| `room_binding_state` | 长期绑定状态 |
| `room_id_source` | `BILIBILI_PROFILE_API` / `DOUYIN_PROFILE` / `MANUAL` |
| `room_checked_at` | 最近自动检查 |
| `room_error_code` | 统一错误 |
| `room_binding_revision` | CAS 版本 |

约束：

```text
CHECK (platform = 'bilibili' OR room_id IS NULL)
CHECK (platform = 'douyin' OR platform_user_id IS NULL)
CHECK (platform = 'douyin' OR web_rid IS NULL)
```

手填使用现有字段，来源为 MANUAL，状态为 UNRESOLVED。ADR-039 已批准绑定增量，
`m101_0002` 已在临时 PG17 验证。平台与账号界面证据见 [M1-01](../development/M1-01/acceptance-20261218.md)。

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

未解析和手填房间可发起自动查询：

```http
POST /api/v1/accounts/{account_id}/room-binding/refresh
If-Match: "account-revision-2"
Idempotency-Key: room-binding-refresh-...
```

手动添加或修改使用 `PATCH /api/v1/accounts/{account_id}` 和 If-Match，单独提交 `{"manual_room_id":"123456"}`。自动绑定成功后用户查询及修改均返回 409。

## 7. 取流守卫

- B站：标准 `room_id` 对应房间 UID 必须等于账号 `mid`。
- 抖音：直播状态查询参数中的数字 UID 必须等于账号 `platform_user_id`。
- 抖音：`web_rid` 对应 owner `sec_uid` 必须等于账号 `sec_uid`。
- 既有绑定按第 2 节核实本场与归属。经 UID 发现或变更长期地址时，状态、reflow 与取流响应所指的 `provider_room_id` 必须一致。禁止用旧场次标识创建新录制。
- B站使用授权官方直播接口。抖音可用授权页面拦截 `web/enter` 或经批准的受控直连，均不解析直播 DOM。两条路径都须通过授权、租约、身份、场次及媒体检查。
- 未绑定、UNKNOWN、TARGET_MISMATCH、NOT_LIVE、锁定/加密或媒体不可用时不得启动 FFmpeg。

## 8. 验收

- 两平台手填后未命中保留原值并可再查，命中后切换为 VERIFIED 并锁定。未核验的手填值不得直接启动录制。
- B站已核验与手填两条路径均断言房间检查期间空间请求次数为 0。无号且空间无候选时断言房间请求次数为 0。
- 手填 B站号且空间无入口时，覆盖同 UID 未开播仍锁定、不同 UID 保留原值、网络失败可再查、并发修改不被覆盖。
- B站不产生短号别名和 `short_id` 业务字段。
- 抖音同 `sec_uid` 跨不同 `provider_room_id` 仍解析长期 `web_rid`。
- 抖音响应只有 `room_id`、没有 `web_rid` 时不得把 `room_id` 当长期地址。
- 未开播时允许 `web_rid=null`，账号仍可通过数字 UID 轮询并返回 `OFFLINE`；
- 首次发现或换绑时先由 UID 状态取得当次 `provider_room_id`，再由 reflow 解析 `web_rid`。
- 正确取得 `web_rid` 后，即使后续状态查询超时，账号绑定仍保留 `web_rid`；
  平台状态单独记录为 `OFFLINE/UNKNOWN`。
- 覆盖已核验房间快速确认、在录复查、慢响应并行 UID、旧场重放与冲突降级。所有取流路径都要核对身份、场次与媒体。
- 自动解析失败保持 UNKNOWN/UNRESOLVED，并可通过有限任务重试。
