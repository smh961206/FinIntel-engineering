# REST API 与前后端契约

[OpenAPI 3.1.1](../../openapi.yaml) 定义 `/api/v1` 契约。[接口查找](api-endpoints.md)按业务指向已挂载的路由与条件。[生成脚本](../../apps/web/scripts/generate-api.mjs)从契约生成前端类型，客户端使用 `openapi-fetch`。未注册路由返回 404，不得伪造业务成功。

[授权通道](platform-session-lifecycle.md)启用时，`POST /auth-sessions` 优先复用有效凭证，返回 Credential 或授权会话。会话的 `qr_url` 固定为空，二维码图片经同源会话校验并禁止缓存。默认 Fake 预览不访问真实平台。

## 公共规则与设计约束

下列为跨业务设计目标。具体游标、分页上限、幂等和版本检查按各路由契约核对。例如逐字稿续页使用分片 UUID，按分 P 与序号定位。

- UUID / 证券代码 / SSE bigint 均字符串；UTC RFC3339 datetime，金融 NUMERIC 序列化十进制字符串，bytes/ms 安全整数范围内非负；超过 JS 安全范围应升级为字符串协议，不能四舍五入。缺失 null 不等于0。日期区间 `[from,to)`；源发表时间不等于入库时间。
- GET 列表使用不透明签名 keyset cursor，排序固定 `(time DESC,id DESC)`（无业务时间用 created_at），时间空值统一 NULLS LAST；cursor 绑定排序/过滤条件和快照上界，改筛选重新开始。搜索结果 cursor 绑定检索快照/索引代次，过期返回409并重查；新数据不会导致同页重复，但跨请求非数据库长事务快照，版本变化需重新查询。limit默认50，max100。业务分页栏按 [ADR-171](../adr/ADR-171.md) 显示准确总条数与总页数。
- 同源 session cookie（HttpOnly/SameSite Strict，HTTPS Secure）；默认宿主机 loopback、检查 Host/Origin 防 DNS rebinding；非 loopback 须显式启用私有局域网访问及密码，默认 HTTPS 和 Secure Cookie。ADR-035 于 2026-12-18 获批指定私有 IPv4 与精确 Origin 的 HTTP 例外，须同时启用 `lan_enabled`、`lan_http_enabled`、`password_required`；例外仅适用于可信局域网，公网远程仍拒绝。`GET /session` 发短 pre-auth session 和 CSRF token；loopback无密码模式仍建立 local session。登录需要 CSRF、限流，成功轮换 session；所有变更检查 CSRF 与 origin，SSE 同样校验 session，媒体访问也授权。不能把 Cookie/API Key/密钥、signed media URL、任意路径或未脱敏堆栈返回 UI。API key 仅写入，配置返回 secret_configured。二维码短时授权图片不得公开缓存。登录授权与被监控账号分离。
- `POST` 长任务返回202 + Location + `{task_id,state,status_url,resource_id,resource_url}`；state 只代表持久登记后的真实任务状态。用户点击取消返回已接收控制请求，非即时终态。任务查询包含结果版本/资源 URL、缺失信息与可取消性。服务端控制研究暂停/恢复，页面关闭不取消。短读请求 GET 或只读复杂检索 POST 同步返回；登录、搜索不是异步任务。下载大文件不阻塞 API 业务事件循环。
- 所有有副作用的 POST（除登录特殊流程）要求 `Idempotency-Key`；相同 actor scope + operationId + key + 同规范化请求 HMAC digest 返回相同已持久回执（含 Location），不同请求返回409；数据库同事务记录命令及回执，不能先登记 key 再独立创建任务。API ledger 初始保留7天候选；长期 task idempotency 保留；过期不保证客户端命令去重。客户端重试必须沿用同 key；不把随机 key 用作领域唯一性。敏感请求 digest 使用 server secret HMAC，不保存密码/API key/plaintext；敏感响应不进通用回执缓存。登录/logout 有专门 session 轮换处理，logout 幂等 no-op。
- PATCH/版本 publish/merge 等使用 `If-Match` 强 ETag，格式服务端生成并与资源版本同事务比较，冲突412；同一 idempotency key 重放先核对已记录命令（包括原 If-Match），再处理当前版本。`resource_revisions` 提案支持原 DDL 缺少 revision 的资源；只读不可变 version 用 hash ETag。没有 If-Match 返回400，过期 version 返回412；版本写入需要 base_version_id 及业务约束，不覆盖原始 ASR/OCR、文章、证据。`PATCH /accounts/{account_id}` 按账号版本独立启停直播监控；兼容 `creator/live-platform` 原单选及全部关闭操作。关闭涉及的进行中录制先显式受控封存，不因设置变更重复启动。
- 错误格式 `application/problem+json`，字段 type/title/status/detail/code/request_id/retryable/field_errors。HTTP 400 参数/协议、401 无认证、403 权限/CSRF、404 不存在、409 状态/幂等冲突、410 媒体已清理、412 ETag冲突、422 Schema/业务验证、429 限流、503 服务未就绪；429/503 Retry-After。业务任务执行失败通过 Task 状态展示，不用 HTTP 500 代表已登记任务后续失败。安全日志只记 request_id、operationId、脱敏错误码。

## 功能域规划与现行列表查询

| 域 | 交互 |
|---|---|
| auth/session | 本地会话、密码登录、平台二维码会话和撤销 |
| creators/accounts | 博主、账号绑定、各平台直播监控独立开关、历史回溯 |
| live/contents/publications | 直播状态、作品/发布、链接导入、重复审核/解除归并 |
| documents/anchors/media | 逐字稿分片、时间轴、不可变版本、人工修订、原文定位、播放/清理 |
| intelligence/events/claims | 事件、情报、证据、核验、历史时点 |
| views/predictions | 观点筛选、预测规则/到期验证 |
| knowledge/research | 混合搜索、会话、消息、研究控制和结果 |
| reports/tasks | 日周报、专题、任务列表、attempt、重跑及取消 |
| prompts/glossary/providers | 模板版本/测试/发布回滚/丢弃草稿、词库草稿丢弃、外部服务策略草稿丢弃、供应商测试 |
| settings | 预算、账本、调度、存储、备份恢复、通知、导出 |
| events | 初始化 snapshot、持久 stream |

### 分页计数

`GET /creators`、`GET /live-sessions`、`GET /tasks`、`GET /tasks/{id}/attempts`、`GET /prompts/{id}/versions` 在 `items`、`next_cursor` 之外返回非负整数 `total_count`。计数与本页数据使用同一只读快照，计数包括游标之前的匹配记录。客户端将总条数除以请求的每页条数并向上取整。仅有一页或无结果时隐藏翻页栏。

博主 `status` 支持 enabled、disabled、unbound、expired。任务 `kind` 精确匹配。直播场次可组合 `creator_id`、`platform`、`state`、时间范围和检索词。总览通过重复的 `exclude_id` 参数排除已单列展示的场次，最多 100 个。详情见 OpenAPI。

### 列表全量搜索与日期范围

`GET /tasks` 另支持可选 `live_session_id` 与 `unrecovered`。前者只返回该可见直播场次关联内容下的任务，场次不可见时返回空列表；后者用于核对未恢复问题。按 [ADR-316](../adr/ADR-316.md)，服务端在分页前按同范围、同输入的有效交付判断恢复，历史状态值保留兼容，筛选及统计须与详情一致。`GET /live-sessions`、`GET /tasks`、`GET /creators` 支持可选 `q`（最长 200 字符），空白分隔的关键词按 AND 组合、普通词在对应资源的可搜索字段内取 OR。输入按字面文本匹配，`%`、`_` 不充当通配符；`#` 前缀用于短编号时仅剥离开头的 `#`。服务端先过滤再分页，因此结果不限于浏览器已加载的页面；带 `state`、`from`、`to` 或 `q` 时，客户端使用新查询键从第一页重取，续页沿用同一组条件。

任务完整交付状态词仅按[任务中心](../design/ui-ux/tasks.md)的交付状态匹配，同一词不再匹配标题或错误码。旧「部分完成」精确匹配待核验，「完成」仅匹配已完成。「输入缺失」仅查对应模拟场景。收工版本 `bec666b1` 的 `q` 已按核验结果区分成功与未核实记录，但仍需补齐「待核验」「结果待核验」并与来源、分页计数交叉[复验](../development/M1-07-delivery-316.md#跨版本补验)。

直播场次搜索覆盖实际标题、原平台昵称、本地博主名、平台、完整与短场次编号、Asia/Shanghai 展示时间、会话与录制状态、已录状态及缺失标题/昵称提示。任务搜索覆盖任务编号、类型或显示名称、平台、状态、控制状态、关联内容、服务端返回的原因和更新时间。博主搜索覆盖档案名、编号及当前有效平台账号的公开标识或昵称。词面无匹配时不回退到已加载数据，也不返回模拟结果。日期范围继续使用 `from` 含、`to` 不含的 UTC 半开区间；Web 日期输入按 Asia/Shanghai 的日界线转换后提交。

## 规划示例 · 提交深度研究（M4-02）

```http
POST /api/v1/conversations/00000000-0000-4000-8000-000000000001/messages
Idempotency-Key: example-research-001
X-CSRF-Token: <session-bound-token>
Content-Type: application/json

{"body":"对比最近30天各博主对科创50的观点","mode":"deep","include_live":false}
```

202 表示 durable task 已创建；Location 指向 `/api/v1/tasks/{id}`。客户端通过 task.result_resource_url / research id 查询研究详情；SSE 负责实时提醒，不是唯一存储。mode/scope/cutoff 在服务端冻结，客户端不能传任意工具/API 参数。knowledge 模式仍可能使用已配置云 LLM 生成，禁止联网搜索和专业数据工具。

## 直播房间绑定

[账号响应](../../backend/src/finintel/collection/creator_models.py)按平台返回 B 站标准 `room_id` 或抖音数字 `platform_user_id` 与长期 `web_rid`，另有来源、状态、最近检查、错误码和版本。抖音当次 `provider_room_id` 只属于直播场次。

新增和更换账号的 `profile_url` 按 [ADR-145](../adr/ADR-145.md) 支持带分享参数的主页、移动主页和本平台 `b23.tv` 或 `v.douyin.com` 短链。短链仅经匿名 HTTPS 解析至同平台主页，再按账号标识调用官方接口。无有效落地主页时不绑定。响应继续返回规范主页。作品导入规则不变。

本地博主列表、创建、详情、修改、账号列表、已有账号监控修改和直播平台切换已在临时 PG17 验证。列表可带本页 accounts。博主与账号分别使用 `"creator-revision-N"` 和 `"account-revision-N"`，账号版本沿用 room_binding_revision。仅修改作品开关时不传 live_enabled。按 ADR-138，博主列表和详情的 `closing_session_id` 指示尚需自然关场的会话；此时立即切换或关闭直播监控返回 409，可通过现有下播安排接口在确认结束后执行。

按 [ADR-058](../adr/ADR-058.md)，自动绑定未命中且博主启用时，可用 `PATCH /accounts/{account_id}` 携带 `If-Match` 单独提交 `manual_room_id`。手填值标记为 `MANUAL`、`UNRESOLVED`，不能直接取流。自动复查使用 `POST /accounts/{account_id}/room-binding/refresh`、`If-Match` 和幂等键。自动核验成功后锁定。身份保存回执不随复查更新，需重新读取账号。抖音的长期房间与 UID 双路径见[绑定与发现规格](live-room-binding-v2.md)。

## 媒体访问

[直播回放](../../backend/src/finintel/recording/playback.py)通过 `GET /live-sessions/{session_id}/playback` 返回时间范围与播放原点。按段读取 `playback/{segment_id}` 的 MP4，归档连续段使用 `archive-hls/{program_id}/index.m3u8` 和同目录的 `{sequence}.ts`。服务端校验归属和可用性，在生成派生文件时持有源媒体，返回私有、禁止缓存的响应。

以下保留通用媒体和导出规划，不能据此判断已开放。

`GET /media/{media_id}/file` 支持 Range 200/206/416；仅在有效授权、媒体 READY、路径归属于 data root 且非 symlink escape 时提供；Nginx internal location 或受控文件流。HLS playlist 只能引用服务器生成的媒体 segment ID，`/media/{media_id}/segments/{segment_id}` 验证归属及状态；禁止任意文件名。流开始先获取短时 reader hold，续期及结束释放；清理流程必须协调 hold；expired=410，missing 明确区分。导出任务冻结选择，已清理原媒体列入 missing_media_ids，不因缺文件伪称完整。下载文件名安全编码，限制 Range 与体积、并发；不公开真实磁盘目录。

## UI 集成

TanStack Query 管理服务器数据，Zustand 仅管理标签页/布局/主题；每个已授权 SPA 维护独立的全局 [SSE](sse.md) 连接和游标，按事件与查询范围刷新，应用内标签页不单独建立 EventSource。来源引用打开冻结版本/anchor，媒体清理只改变播放可用性。分页和新事件不强行跳转阅读位置；重试应复用 idempotency key。前端用契约 mock 生成请求、响应和异常 fixtures；构建阶段校验 openapi 及生成 TypeScript，不允许使用 any 规避核心 DTO。API 兼容变更新增可选字段/新 endpoint；破坏性变更提升协议版本。

参考：[OpenAPI 3.1.1](https://spec.openapis.org/oas/v3.1.1.html)。

## 逐字稿阅读断点（ADR-155、ADR-308）

`GET /contents/{content_id}/transcript` 保留原 ASR 分片分页及起止时间接口。已发布且完整输入窗口仍匹配当前原稿/校对稿时，分片可附加 `reading_breaks`，其中 `sentence_ends`、`paragraph_ends` 是当前展示文字的 Unicode code point 结束偏移，`layout_version_id` 指向不可变派生布局，`simulated` 标明离线样本。布局缺失/失效时返回空值并允许前端临时分句。句子可跨源分片，点击使用第一源分片的真实时间；显示与复制时间按播放器回放原点换算。

[逐字稿接口](../../backend/src/finintel/live_documents.py)在左片返回可选的 `audio_gap_after`。相邻片之间有正时长空档且与已核验的音频缺口相交时，强制收句收段，跨页仍有效。普通停顿或单独视频缺口不触发该规则。缺字段时兼容旧数据。详见 [ADR-308](../adr/ADR-308.md)。
