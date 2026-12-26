# FinIntel · 直播房间绑定与取流实施规格 V1.1（历史）

- 日期：2026-12-14
- 状态：历史。ADR-025 取消此版自由覆盖和 B站短号，ADR-058 允许未核验时手填，成功后锁定
- 权威决策：ADR-016
- 关联需求：FR-01、FR-02、AT-039～045、UI-033～034
- 实施任务：M1-01 负责房间绑定与编辑；M1-02 负责取流守卫、录制和恢复
- 平台门槛：保留 POC-03 的 B 站/抖音能力矩阵；真实平台验证须单独授权

> 当前实施规格见[现行 V2](../architecture/live-room-binding-v2.md)。本文件仅保留人工覆盖、短号别名和
> `PENDING_VERIFICATION` 等历史设计，不得作为当前 POC 或正式产品实现依据。

## 1. 目标与术语

添加平台账号后，系统优先自动找出该账号当前可用的直播间标识；自动结果必须经过房间
归属校验。用户可修改绑定；自动解析失败时允许手工填写。无论房间号来自自动还是人工，
都只能作为发现入口，不能绕过取流前校验。

| 术语 | 平台 | 语义 |
|---|---|---|
| `external_uid` | B站 | 空间账号 UID，长期身份标识 |
| `room_id` | B站 | 标准/长房间号，规范绑定值 |
| `short_id` | B站 | 可选短号；`0` 表示无短号 |
| `external_uid` | 抖音 | `sec_uid`，主播长期身份标识 |
| `web_rid` | 抖音 | 直播间公开路由号；可能随直播/页面版本变化 |
| `provider_room_id` | 抖音 | 直播响应内部 `room.id_str` 等会话级房间 ID；不等同 `web_rid` |
| `LiveSession` | 两平台 | 一次真实直播；不得以直播间号代替会话 ID |

## 2. 用户流程

### 2.1 添加平台账号

```text
用户添加 B站空间 URL 或抖音主页 URL
→ 解析并展示平台账号身份
→ 保存博主/平台账号
→ 后台立即尝试房间自动解析
→ 展示 解析中 / 已获取 / 待人工填写 / 待验证 / 冲突 / 未知
```

房间解析失败不得回滚已经验证的平台账号。添加成功后持续显示解析状态和重试入口。

### 2.2 自动解析

- B站：使用账号 UID 查询平台房间信息；有房间时读取规范 `room_id`、`short_id`、
  `roomStatus`、`liveStatus`。
- 抖音：在已授权浏览器会话中打开 `https://www.douyin.com/user/<sec_uid>`，读取当前
  直播状态及 `live.douyin.com/<web_rid>` 入口；必要时从平台页面响应提取。
- 自动结果只有在房间归属校验通过后才能进入 `VERIFIED`。
- `NO_ROOM`、`OFFLINE`、`UNKNOWN` 是不同状态；页面无入口不能直接变成 `OFFLINE`。

### 2.3 人工填写与修改

- 未取得绑定或自动结果不可用时，UI 显示“请填写直播间号”。
- B站接受纯数字短号或标准号；也可粘贴 `live.bilibili.com/<数字>`，系统只提取数字。
- 抖音接受纯数字 `web_rid`；也可粘贴 `live.douyin.com/<数字>`，系统只提取数字。
- 不以数字位数区分短号和标准号。
- 保存人工值前先做平台路由规范化；可用时同时做归属校验。
- 当前无法完成归属校验时保存为 `PENDING_VERIFICATION`，显示原因；正在进行的已有录制
  不因此中止，但在验证通过前不得启动新的直播会话。
- 保存人工值时绑定模式切换为 `MANUAL`。系统不得静默用自动结果覆盖；用户必须显式选择
  “恢复自动获取”。
- 格式非法或已明确归属不匹配的新输入不得替换旧有效绑定；旧值进入别名/回退历史。

## 3. 绑定状态模型

`binding_mode`：

| 值 | 含义 |
|---|---|
| `AUTO` | 系统可解析并更新当前绑定 |
| `MANUAL` | 用户输入为准；自动结果只可用于验证或展示建议 |

`binding_state`：

| 值 | 含义 | 是否可启动录制 |
|---|---|---|
| `UNRESOLVED` | 尚未解析或没有可用输入 | 否 |
| `RESOLVING` | 自动解析进行中 | 否 |
| `PENDING_VERIFICATION` | 有候选房间号，但归属/状态尚未核实 | 否 |
| `VERIFIED` | 房间归属已核实；仍需直播状态 `LIVE` 才可录制 | 仅平台状态 LIVE 时 |
| `INVALID` | 格式、房间不存在或归属不匹配 | 否 |
| `CONFLICT` | 自动结果与人工值或上次绑定矛盾 | 否，等待用户处理 |

`provider_state` 与绑定状态独立：

```text
NO_ROOM
OFFLINE
LIVE
UNKNOWN
```

`NO_ROOM` 仅用于平台明确表示账号没有直播间。认证、限流、网络、页面未渲染和 Schema
变化均映射 `UNKNOWN`。

## 4. 平台解析与校验

### 4.1 B站

自动候选来源按以下优先级：

1. 平台房间信息接口按 UID 返回的规范房间；
2. 空间资料中的 `live_room.roomid`；
3. 空间页面中受控的 `live.bilibili.com/<数字>` 链接。

规范化规则：

```text
输入短号或标准号
→ 请求房间播放信息接口
→ 校验 code == 0
→ 保存 data.room_id（标准号）
→ 保存 data.short_id（无短号时为 0）
→ 校验 data.uid == PlatformAccount.external_uid
```

进一步读取：

```text
data.live_status
data.is_hidden
data.is_locked
data.encrypted
data.pwd_verified
data.playurl_info.playurl.stream[]
```

任何数字长度判断、空间提示值或用户输入都不能替代上述校验。若平台明确返回无房间，
状态为 `NO_ROOM`；若账号有房间但当前未开播，绑定可为 `VERIFIED`、直播状态为 `OFFLINE`。

### 4.2 抖音

自动解析以 `sec_uid` 为监控键，不以历史直播间号为监控键：

```text
sec_uid
→ 读取个人主页当前直播入口/响应
→ 提取 web_rid
→ 打开当前直播间
→ 校验 anchor.sec_uid == PlatformAccount.external_uid
→ 保存本次 web_rid 与 provider_room_id
```

抖音不保证离线主页存在直播间入口，也不保证 `web_rid` 永久不变。自动发现失败时：

- 无法确认是否有直播能力：`UNKNOWN`；
- 用户可输入当前直播间号，保存为候选或 `PENDING_VERIFICATION`；
- 直到归属校验成功，不得启动录制或把该房间计入直播会话。

人工或缓存值在直播间打开后必须重验；若主播 `sec_uid` 不匹配，拒绝该房间并标记
`INVALID` 或 `CONFLICT`，不能只看昵称、标题或封面。

## 5. 绑定优先级与并发

1. `MANUAL` 模式下人工值为用户意图，自动任务只能验证、补全标准号/别名并提出建议。
2. `AUTO` 模式下，新解析结果通过校验后可以 CAS 更新绑定，并写审计和 SSE 事件。
3. 保存人工值、自动更新和“恢复自动获取”使用账户级乐观版本；旧任务结果不得覆盖新版本。
4. 同一账号同时最多一个房间解析任务；任务参数包含平台、`external_uid`、绑定模式和输入
   哈希，重复投递幂等。
5. 旧绑定保留为别名/历史证据供排查，但只有当前绑定可参与新一轮开播判断。

### 5.1 自动解析触发与状态迁移

立即触发：

- 新建平台账号；
- 用户将绑定模式切回 `AUTO`；
- 平台凭证从未授权/过期恢复为有效；
- 账号页面发生明确直播间变化且用户选择重新解析。

延后触发：

- `UNRESOLVED` 或 `UNKNOWN` 账号在下一次正常 live monitor 调度时有限重试；
- 已绑定房间在取流阶段返回 `ROOM_NOT_FOUND`、`TARGET_MISMATCH` 或
  `UNSUPPORTED_LIVE_FORMAT` 时，先生成异常事件并提示，不在同一请求内无界重试；
- 自动重试使用持久任务、指数退避和 deadline。失败不删除最近有效绑定，不用高频页面刷新
  规避平台限制。

| 事件 | 原状态 | 新状态 | 说明 |
|---|---|---|---|
| 创建账号 | 无 | `UNRESOLVED` → `RESOLVING` | 异步任务登记后才显示解析中 |
| B站明确无房间 | `RESOLVING` | `UNRESOLVED` + `NO_ROOM` | 允许人工填写 |
| 自动/人工身份核验成功 | `RESOLVING` / `PENDING_VERIFICATION` | `VERIFIED` | 平台未开播时 provider 状态为 `OFFLINE` |
| 页面无入口或接口未知 | `RESOLVING` / `PENDING_VERIFICATION` | 保留原状态或 `PENDING_VERIFICATION` | provider 状态 `UNKNOWN`，禁止启动新会话 |
| 人工值暂无法核验 | `UNRESOLVED` / `VERIFIED` | `PENDING_VERIFICATION` | 旧值保留为回退别名；不终止已有录制，不启动新会话 |
| 输入非法 | 无旧值 | `INVALID` | 不保存为有效 `room_id` |
| 输入非法 | 有旧值 | 保留旧状态 | 记录字段错误，旧绑定仍可用 |
| 身份不匹配 | 无旧值 | `CONFLICT` | 拒绝候选 |
| 身份不匹配 | 有旧值 | 保留旧状态 | 记录 `TARGET_MISMATCH`，优先告警 |
| 恢复 AUTO | 任意 | `RESOLVING` | 仅切换后续刷新权限，不立即停止录制 |
| 清除绑定 | 任意 | `UNRESOLVED` | 需用户确认；活动录制按停止策略单独处理 |

自动解析任务必须携带 `account_revision_expected`。任务完成时若账号 revision 已变化，只
登记历史候选与冲突事件，不发布结果。

## 6. 数据与 API 契约影响

实施时建议把以下字段作为可查询业务字段，不只放入无约束 JSON：

| 字段 | 类型 | 说明 |
|---|---|---|
| `room_id` | `text NULL` | 当前规范或待验证候选；B站标准号/抖音当前 `web_rid` |
| `room_binding_mode` | `text NOT NULL` | `AUTO` / `MANUAL` |
| `room_binding_state` | `text NOT NULL` | 第 3 节枚举 |
| `room_id_source` | `text NULL` | `PLATFORM_API` / `PROFILE` / `USER` / `CACHE` |
| `room_id_aliases` | `jsonb NOT NULL DEFAULT '[]'` | 短号、原始输入、历史路由号，去重且脱敏 |
| `room_checked_at` | `timestamptz NULL` | 最近成功检查 |
| `room_error_code` | `text NULL` | 统一错误码 |
| `room_binding_revision` | `integer NOT NULL DEFAULT 0` | CAS 版本 |
| `room_binding_next_retry_at` | `timestamptz NULL` | 下次有限自动重试时间 |
| `room_binding_attempt` | `integer NOT NULL DEFAULT 0` | 连续绑定解析尝试次数 |

迁移要求：

- 使用 Alembic 增量，不直接修改已发布 revision 或参考 DDL 当正式库。
- 既有 `room_id` 可保持可空并兼容迁移；默认 `binding_mode=AUTO`、
  `binding_state=UNRESOLVED`。
- 既有非空 `room_id` 在迁移时保守回填为 `MANUAL + PENDING_VERIFICATION`，来源标为
  `LEGACY`，迁移完成后由后台任务逐个验证；没验证前不得用于新会话。
- `platform_accounts` 增加索引候选：
  `(platform, room_binding_state, room_binding_next_retry_at)`，用于有限重试扫描；
  不要以 `room_id` 作为跨平台唯一定位。
- 若实现持久重试，增加独立的 `room_binding_next_retry_at` 和 `room_binding_attempt`，
  不复用作品监控游标。
- 服务端 DTO 与 OpenAPI 先评审，再由 OpenAPI 生成 TS 类型，禁止手写重复类型。
- `LiveSession.room_id` 保留“当时绑定快照”；抖音内部 `provider_room_id` 作为会话级字段或
  已验证的扩展字段独立保存。

建议 API 行为：

- `Account` 响应增加绑定模式、状态、来源、别名、检查时间和错误码。
- `AccountPatch` 或等价命令接受人工房间号、仅数字/允许的平台直播 URL、预期 revision 和
  `reset_to_auto` 意图。
- 每次修改返回异步/完成状态及可理解错误；归属冲突使用明确错误，不返回虚假成功。

人工修改请求示例：

```http
PATCH /api/v1/accounts/00000000-0000-4000-8000-000000000001
If-Match: "account-revision-3"
Idempotency-Key: room-binding-20261214-001
Content-Type: application/json

{
  "room_binding": {
    "mode": "MANUAL",
    "input": "7777"
  }
}
```

切换自动请求示例：

```json
{
  "room_binding": {
    "mode": "AUTO",
    "reset_to_auto": true
  }
}
```

响应至少包含：

```json
{
  "id": "00000000-0000-4000-8000-000000000001",
  "room_id": "545068",
  "room_binding_mode": "MANUAL",
  "room_binding_state": "VERIFIED",
  "room_id_source": "USER",
  "room_id_aliases": ["7777", "545068"],
  "room_checked_at": "2026-12-14T00:00:00Z",
  "room_error_code": null,
  "room_binding_revision": 4
}
```

状态码：

- 同步验证成功：`200`；
- 已持久登记异步解析且尚无结果：`202` + task `Location`；
- 非法格式或跨平台 URL：`422`；
- 账号/revision 过期或不匹配：`409/412`；
- 房间存在但归属不匹配：`422`，`code=TARGET_MISMATCH`，不得保存为有效绑定；
- 网络/认证未知：保留原绑定并返回可重试业务状态，不用 `404` 伪造“没有房间”。

## 7. UI 要求

博主详情的每个平台账号显示：

```text
直播间绑定
来源：自动获取 / 人工填写
当前房间号
短号/标准号别名（B站）
状态：解析中 / 待验证 / 有效 / 无房间 / 未知 / 冲突 / 无效
最近检查时间
[编辑房间号] [重新自动获取] [恢复自动获取]
```

添加博主时，平台身份校验与房间解析分开展示。房间解析中或失败不影响账号保存；页面应
说明“未验证的房间号不会用于录制”。人工保存后显示候选值、旧值回退入口和验证结果；
明确非法/归属冲突的提交不替换旧有效绑定，不静默覆盖用户意图。

## 8. 取流守卫

### 8.1 B站

```text
当前候选/人工短号或标准号
→ getRoomPlayInfo
→ data.room_id 规范化
→ data.uid == 平台账号 UID
→ data.live_status == 1
→ 非隐藏/锁定/未通过加密校验
→ 选择非 DRM 的 AVC FLV 或 HLS
→ host + base_url + extra
→ 短期 SecureRef
→ FFmpeg
```

### 8.2 抖音

抖音正式取流路径直接请求网页直播间的 `web/enter` 接口，**不启动 Chromium**。`web_rid`
来自已验证的当前房间绑定；Cookie 从已解密的内存 Storage State 直接读取，接口和本地签名
封装在 Douyin Adapter 中，不让调用方拼 query 或直接执行签名脚本。

```text
sec_uid + 当前 web_rid
→ 规范化 query
→ 生成 a_bogus
→ GET https://live.douyin.com/webcast/room/web/enter/
→ 校验 data.data[0]、data.user 和直播状态
→ 校验 anchor.sec_uid == 平台账号 sec_uid
→ 解析 room_data.stream_url
→ 合并 ORIGIN FLV/HLS 候选
→ 选择 FLV 或 HLS
→ 短期 SecureRef
→ FFmpeg
```

请求参数的最低契约：

```text
aid               = 6383
app_name          = douyin_web
live_id           = 1
device_platform   = web
language          = zh-CN
browser_language  = zh-CN
browser_platform  = Win32
browser_name      = Chrome
browser_version   = 116.0.0.0
web_rid           = 当前数字房间号
msToken           = adapter 配置；可为空但不得写入日志
a_bogus           = 对规范化 query 生成的短期签名
```

签名与发送必须使用同一最终 query 和同一 User-Agent；签名后不得重新排序、增删参数或
手工修改编码。`a_bogus` 是短期调用凭证，不持久化、不返回前端。

Adapter 内部方法契约：

```python
async def get_douyin_web_stream_data(
    url: str,
    proxy_addr: OptionalStr = None,
    cookies: str,
    ms_token: str | None = None,
) -> DouyinWebStreamData: ...
```

- `url`：仅接受 `https://live.douyin.com/<数字 web_rid>`，不得接受任意网页或非 HTTPS 地址。
- `proxy_addr`：可选运行参数，不得持久化明文到任务 payload、普通日志或错误响应。
- `cookies`：必须由加密平台凭证/授权会话现场取得；为空返回 `AUTH_EXPIRED`，禁止固定值。
- `ms_token`：正式 Collector 只从当前授权 Cookie 的 `msToken` 读取；缺失时按官方 Web 参数为空，不读取固定值、secret 或环境变量伪造。
- 返回值：规范化后的主播 `nickname/sec_uid`、公开 `web_rid`、会话级 `provider_room_id`、
  `status`、FLV/HLS 候选和观察时间。不得把包含 Cookie、签名 query 或完整媒体 URL 的
  `room_data` 原样写入普通业务记录。

ADR-102 已批准正式 Collector 使用固定 `smh961206/DouyinLiveRecorder@f731dd28...`
（与 ADR-023 审计的 `add187f8...` 文件相同）的 MIT `src/ab_sign.py` 审计改写版，记录
commit、文件 SHA-256、许可证、NOTICE 和 golden fixture。实现为纯 Python 本地模块，
不加载外部 JavaScript、不执行 Shell、不引入固定 Cookie；只对状态、reflow、`web/enter`
三条固定官方只读端点签名，并仍由私有单跳出口完成公网 DNS、TLS 和对端核对。

请求头：

```text
Referer    = https://live.douyin.com/<web_rid>
User-Agent = adapter 运行时配置或已授权会话记录的浏览器版本
Cookie     = 加密 Storage State 解出的 ttwid、msToken 等必要 Cookie
```

禁止把示例 Cookie 或账号 Cookie 写入源码、固定 fixture、Git、SSE、普通日志或模型输入。
Cookie 在内存中由加密 Storage State 筛选同一授权下的抖音条目，只用于本次 adapter 调用。
Cookie 缺失或结构异常时不得以空字符串冒充可用会话。直连遇到拒绝或结构不符时，可在同一
授权传输租约内回退现有官方只读页面；不访问 `profile/self`，明确失效仍按原规则阻断。

响应解析顺序：

1. 将响应强制解析为 JSON 对象；空响应、非 JSON、风控页或 `code` 非成功均返回显式错误。
2. 读取 `data.data[0]` 作为 `room_data`，读取 `data.user.nickname` 作为展示名；
   `data.data` 为空不能被当作正常下播，应返回 `UNSUPPORTED_LIVE_FORMAT` 或
   `PLATFORM_UNAVAILABLE` 并保留原始脱敏错误证据。
3. 校验 `data.user.sec_uid`（字段存在时）或房间 anchor 身份与平台账号 `sec_uid` 一致；
   身份不匹配时返回 `PERMISSION_DENIED`/`TARGET_MISMATCH`，禁止交给录制器。
4. 仅当 `room_data.status == 2` 时视为可尝试取流；其他状态返回 `NOT_LIVE`，未知状态
   返回 `UNKNOWN`。
5. 读取 `room_data.stream_url`。字段不存在时返回 `UNSUPPORTED_LIVE_FORMAT`，提示当前
   电脑端不支持该直播类型或玩法，不能声称直播不存在。
6. 若存在 `stream_url.live_core_sdk_data`：
   - 遍历全部 `stream_url.pull_datas[*].stream_data` 并记录质量键，不依赖字典键顺序
     选择“第一个”；
   - 若没有 `pull_datas`，读取 `live_core_sdk_data.pull_data.stream_data`；
   - 对 `stream_data` 再解析 JSON，得到 `data.origin.main` 等实际媒体地址。
7. 当 `data.origin.main` 存在时，读取 HLS/FLV 地址和 `sdk_params.VCodec`，生成追加
   `codec` 参数的 ORIGIN 候选；按 `{**origin_candidates, **platform_map}` 合并到
   `hls_pull_url_map` / `flv_pull_url`，平台已有同名键保持优先。只有 `VCodec` 非空时
   才追加 `codec` query，必须使用 URL query API，不手工拼接 `?`/`&`。
8. 选择候选时必须排除空 URL、未知协议、DRM/加密及不允许的输入；媒体地址拼接完成后
   仍要经过 URL、DNS、重定向和进程边界检查，再交给 FFmpeg。

媒体 URL 不写入普通数据库、队列 payload、SSE、日志、模型输入或导出。播放签名过期、
重定向、断流或会话变化时重新解析，不能无限复用旧 URL。

该路径替换原先“打开直播页后监听签名请求”的候选实现。若 `web/enter` 返回风控、
空响应或平台结构变化，记录 `RATE_LIMITED`、`SCHEMA_CHANGED` 或
`PLATFORM_UNAVAILABLE`，不能自动退回浏览器抓流并标记成功。

### 8.3 观测与审计

- 发布房间绑定事件：`live_room_binding_started`、`live_room_binding_resolved`、
  `live_room_binding_needs_manual`、`live_room_binding_rejected`、
  `live_room_stream_resolved`、`live_room_stream_failed`。
- 指标建议：`live_room_binding_total{platform,mode,state}`、
  `live_room_binding_duration_seconds{platform,outcome}`、
  `douyin_web_enter_total{outcome,error_code}`。不得把账号 UUID、房间号、Cookie、签名 URL
  或 `msToken` 作为指标标签。
- 结构化日志记录 platform、account_id 的内部关联 ID、source、binding state、任务/attempt
  ID、duration、脱敏 error_code；不得记录 Cookie、完整 query、签名 URL、房间正文或媒体
  响应体。
- 房间绑定变更写业务审计：操作者、旧/新模式与状态、规范化前后值、来源、错误码和时间。
  SSE 通知只带资源 ID、revision、绑定状态和可展示摘要。
- 指标显示自动解析成功率、人工补充率、身份冲突率、Douyin `web/enter` 错误分类和
  从发现开播到媒体可用的时延。

## 9. 错误与降级

| 情况 | 绑定结果 | 用户提示 |
|---|---|---|
| 平台明确无房间 | `UNRESOLVED` + `NO_ROOM` | 可填写直播间号或稍后重试 |
| 有房间、未开播 | `VERIFIED` + `OFFLINE` | 已绑定，等待开播 |
| 页面无直播入口/字段缺失 | `UNRESOLVED` 或原状态 + `UNKNOWN` | 可人工填写，不能断定未开播 |
| 人工值暂无法核验 | `PENDING_VERIFICATION` + `UNKNOWN` | 保存候选，不启动新会话 |
| 用户输入非数字/非法 URL | 无旧值时 `INVALID`；有旧值时保留原状态并记输入错误 | 提示合法格式 |
| 房间归属不匹配 | 无旧值时 `CONFLICT`；有旧值时保留原状态并记冲突错误 | 拒绝候选并显示原因 |
| 登录失效/权限不足 | `UNKNOWN`，原绑定保留 | 重新授权后重试 |
| 媒体 URL 过期 | 绑定不必失效 | 重新解析媒体，不丢直播会话 |

房间绑定错误的稳定候选码：

```text
INVALID_INPUT
NO_ROOM
ROOM_NOT_FOUND
TARGET_MISMATCH
AUTH_EXPIRED
PERMISSION_DENIED
RATE_LIMITED
NETWORK_ERROR
PLATFORM_UNAVAILABLE
UNSUPPORTED_LIVE_FORMAT
SCHEMA_CHANGED
```

错误码、retryable、retry_after 和用户可执行动作分开保存；不得把网络错误映射为
`NO_ROOM`，也不得把缺 `stream_url` 映射为“直播已结束”。

## 10. 验收场景

| ID | 场景 | 必须结果 |
|---|---|---|
| AT-039 | 添加已有房间的 B站账号 | 自动取得标准号及短号别名；不阻塞账号保存 |
| AT-040 | B站人工输入短号/标准号 | 均规范为标准号；错误 UID 被拒绝；直播流可解析 |
| AT-041 | 添加抖音账号 | 开播时从主页解析当前 `web_rid`；无入口时为 UNKNOWN 而非 OFFLINE |
| AT-042 | 抖音人工填写 | 输入可保存；主播身份验证通过后才允许录制，`web_rid` 变化可重新绑定 |
| AT-043 | 自动结果与人工覆盖并发 | 人工值不被静默覆盖；恢复 AUTO 后允许新结果 CAS 更新 |
| AT-044 | 取流前守卫 | 错误房间、身份不匹配、未开播、未知、过期 URL 均不得启动 FFmpeg |
| AT-045 | 抖音 `web/enter` 取流 | `web_rid` 查询、身份校验、`status=2`、`stream_url` 和 ORIGIN 候选正确；风控/空数据/异常不假成功 |
| UI-033 | 房间绑定状态与错误 | 状态、来源、别名、最近检查及操作清晰可辨 |
| UI-034 | 人工修改与恢复自动 | 成功后显示生效值/待验证；失败保留旧值；无静默覆盖 |

### 10.1 最低测试矩阵

| 层 | 必测 |
|---|---|
| 纯单元 | B站数字/URL 规范；短号/标准号；抖音 `web_rid` 规范；平台 host 拒绝；状态迁移；错误码映射；ORIGIN 候选合并；query 参数安全拼接 |
| B站 Adapter | 有房间/无房间/直播中/离线；短号 `7777` → 标准号 `545068`；`short_id=0`；UID 不匹配；匿名、限流、Schema 变化 |
| 抖音 Adapter | `status=2`；`data.data` 空；`stream_url` 缺失；`pull_datas` 多质量；仅 `live_core_sdk_data`；无 ORIGIN；有 ORIGIN；`VCodec` 缺失；空响应/风控；JSON 解析失败；`sec_uid` 不匹配 |
| Cookie/签名 | Cookie 从 Storage State 内存解出且不启动 Chromium；缺失 Cookie 的显式错误；`msToken` 来源；日志中不存在 Cookie、完整 query、`a_bogus`；固定 `a_bogus` fixture 回归 |
| DB/并发 | 自动与人工同时修改；旧 revision 任务迟到；重复任务幂等；事务失败回滚；迁移回填旧 `room_id`；索引和状态筛选 |
| API 契约 | `200/202/409/412/422`；Problem Details；`If-Match`；`Idempotency-Key`；OpenAPI/生成 TS 类型；`MANUAL` 不被自动覆盖 |
| 前端 | 添加后立即显示解析中；自动/人工/待验证/冲突/未知/无房间；编辑短号与 URL；失败提示；恢复 AUTO；刷新和 SSE 后状态不倒退 |
| 取流集成 | B站 UID/状态/DRM/隐藏/锁定；抖音身份/status/stream_url/ORIGIN；媒体 URL 签名过期；错误前不启动 FFmpeg |
| 安全 | `web_rid` 非数字、非平台 URL、userinfo、非 HTTPS、私网/CDN 重定向；签名 URL 脱敏；Cookie 不进入日志和 DB |
| 真实平台门槛 | 仅在用户明确授权的账号/时间内验证自动解析、人工覆盖和实际 FLV/HLS；Fake 与真实结果分开记录 |

## 11. 实施顺序与完成定义

### 11.1 M1-01：房间绑定

1. 评审本规格、ADR-016、Account/AccountPatch DTO 和迁移草案。
2. 更新 `openapi.yaml` 与契约样本；正式验证后生成 TS 类型。
3. 添加 Alembic 增量、ORM、状态/索引/默认值，执行升级、降级和旧 `room_id` 回填测试。
4. 实现 domain service：输入规范化、状态迁移、AUTO/MANUAL 优先级、CAS、审计和事件。
5. 实现持久解析任务、重试/deadline/idempotency、旧 revision 拒绝和 Fake Adapter。
6. 实现 B站短号/标准号/UID 校验；实现抖音主页当前入口发现和手工候选延迟验证。
7. 实现博主详情房间绑定区、添加流程、编辑/恢复 AUTO、错误和 SSE 刷新。
8. 通过 AT-039～043、UI-033～034、OAS/DB/UI Fake E2E 后，才可标记对应范围 passed。

### 11.2 M1-02：取流守卫与录制

1. 实现统一 `LiveStreamResolver` 端口；输入为已登记账号、revision 和候选绑定。
2. 实现 B站 `getRoomPlayInfo` 归一化、UID/状态/可见性/DRM 校验和 FLV/HLS 候选。
3. 实现抖音 `get_douyin_web_stream_data`：纯 HTTP、动态请求头、加密 Cookie 来源、
   本地 `a_bogus`、`web/enter`、`stream_url`、SDK/质量流和 ORIGIN 候选；该直播取流函数
   不得调用 Chromium。作品获取仍遵守 ADR-017/020/022/024 的 Chromium 通道。
4. 通过 AT-044、AT-045 的 Fake/契约/安全测试后，才接入 RecorderSupervisor。
5. 实现短期 `SecureRef`、媒体 URL 刷新、断流重连和单上游并发约束。
6. 记录绑定、取流和媒体错误指标；对任何身份不匹配、未知状态或风控在启动 FFmpeg 前阻断。

### 11.3 完成定义

- OpenAPI、DTO、迁移、ORM、服务、任务、UI、Fake Adapter、测试和文档一致。
- 真实 PostgreSQL 验证 CAS、迁移回填、并发人工覆盖和旧任务不发布。
- `MANUAL` 不被自动任务静默覆盖；B站短号/标准号结果一致；抖音直播间归属匹配。
- 任何未经真实平台授权验证的能力只记录为 `mock_only` 或 `NOT_RUN`，不得标为 `passed`。
- 真实平台验证单独记录授权引用、时间、账号范围、平台响应结构、媒体协议和未测项。

## 12. 明确不在本规格内

- 不承诺抖音存在永久不变的 `web_rid`，也不承诺离线时一定能解析到直播间。
- 不引入第三方数据供应商、Redis、Kubernetes、对象存储或新模型。
- 不绕过验证码、DRM、付费权限、访问控制或限频。
- 不新增平台写操作，不自动关注、评论、点赞、私信或交易。
