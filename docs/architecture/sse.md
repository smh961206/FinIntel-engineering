# SSE 实时事件协议 V0.5

> V1.0 状态同步：ARCH-57～70 已确认。M0-04 已在真实 PG17 上验证 Snapshot、
> Replay、Last-Event-ID、心跳、慢客户端隔离、cursor ahead、unknown schema、prune reset
> 与 epoch reset；正式入口已由 M0-03/M0-04 集成完成。
> 以下为 V0.5 契约技术内容。

REST 负责命令与资源快照，SSE 负责服务端到浏览器单向通知。全局持久流（每个授权 SPA 一个），不是每个直播/研究一个连接。使用[事件 Schema](../../schemas/events/event.schema.json) 的 topic 判别 payload；SSE 事件的 JSON payload 不使用 DB 原行序列化。`stream.reset` 是独立控制帧 schema，不属于业务事件。

## 1. 帧与数据

`GET /api/v1/stream?epoch=<uuid>&after=<decimal-string>`，cookie 同源认证，响应 `Content-Type: text/event-stream; charset=utf-8`、`Cache-Control: no-cache, no-transform`、`X-Accel-Buffering: no`，Nginx 禁止 proxy buffering/压缩、read timeout 大于 heartbeat（建议60s以上），保持15秒 comment heartbeat。[流接口](../../backend/src/finintel/runtime/api.py)使用 StreamingResponse，发送 `retry: 3000`；心跳 comment 不推进 cursor，不需要写 DB。OpenAPI 3.1.1 将流建模为 text/event-stream string，独立 JSON Schema 校验已解析 data，不能把 SSE 当一次 JSON 响应。

```text
id: 101
event: task.completed
data: {"schema_version":"1","epoch":"00000000-0000-4000-8000-000000000001","event_id":"101","occurred_at":"2026-12-13T09:00:00Z","object_id":"00000000-0000-4000-8000-000000000002","topic":"task.completed","payload":{"task_id":"00000000-0000-4000-8000-000000000002","state":"SUCCESS","attempt_no":1,"progress":1,"reason":null}}

: ping

```

`event:` 与 JSON topic 相同，`id:` 与 event_id 相同；epoch 从 snapshot 获取，event_id 是十进制字符串（JS BigInt/比较字符串长度后字典序，不转 Number）。`occurred_at` 是提交的领域事件发生/登记时间，不用于排序；按 commit-ordered id 排序。普通变更通知带 resource_id/revision/version_id，客户端精确 refetch。transcript events 带 anchor/time range，timeline events 带 base_version_id/new version，若本地 base 不匹配则 refetch。task progress 仅有限任务比例，直播录制显示时长。研究功能仍在规划。research.delta 是带 attempt_id/sequence 的持久草稿，批量缓冲 250~1000ms候选再写，绝不当正式报告；重复、乱序按 sequence 去重/重取，attempt 改变清空旧草稿，research.final 只从已提交版本获取正式答案。研究工具事件不携带私有推理、凭证、完整敏感参数。

## 2. 无丢失的初始化与重连

[ADR-305](../adr/ADR-305.md) 的读取规则适用于所有页面。服务端校验游标后，同一快照中已追平水位的请求省略事件明细查询。浏览器在同一批中按查询键去重，按场次、内容与用量范围更新。缺少可靠归属时保留大范围刷新。隐藏页暂存普通查询的失效状态，可见时合并重读，录制播放、凭据与基础健康查询保留即时更新，退出时清空等待集合。每个已授权 SPA 保留独立连接及重连游标。

1. `GET /snapshot` 在 PG REPEATABLE READ 只读事务中读取 event_cursor 与 dashboard aggregate，返回 `{epoch,cursor,...}`；其他页面用 REST 单独获取资源，先建立全局流并缓冲变化，GET 完成后按 resource revision 去重/重取；不要把初次请求的页面数据视作全局快照的一部分。
2. EventSource 连接 `after=cursor`，自动重连时 Last-Event-ID header 优先于初始 after；服务端以 snapshot epoch 校验。首次 replay 按 `event_id > after ORDER BY event_id LIMIT N`；每批短事务。当前 SSE 在无新事件时默认每秒轮询，默认每两秒复查会话，有事件时连续读取；连接不能持有长期数据库事务/连接，避免连接池耗尽。
3. 每次取批在同一快照判断 epoch/最早可读 event id/当前 high watermark；若 after 已过保留边界、比 high watermark 更新、epoch 已改变或协议不兼容，发送 `event: stream.reset` + `{reason,snapshot_url}` 不带 id，关闭；客户端关闭旧 EventSource、刷新 snapshot/活动页面、重建流。完整 stream 不做服务器端按对象过滤，避免游标洞无法区分；未来过滤需要独立协议。
4. 如果回放过程中清理/restore 发生，同样检测边界，不跳过缺口。前端仅在接受持久事件后更新本地 last_applied；浏览器原生 Last-Event-ID 可能早于应用处理完成，若处理异常/未知 topic/JSON 失败，应显式 close、以已应用游标重连或执行 reset；刷新页面默认重新 snapshot。SSE 至少一次、前端幂等，不承诺 exactly-once delivery。
5. 慢客户端设有限批/发送缓冲、写入超时；断开后重放，不无限内存缓存；鉴权失效关闭，客户端重新验证 session。后端工作继续，页面只读状态不影响录制/AI。

## 3. 数据库提交顺序

沿用 ARCH-37：业务事务完成其他写入后最后锁 event_cursor singleton 行，原子递增 last_id、同事务插入 domain_events、立即 COMMIT；不使用普通 sequence 分配即假设提交顺序。多事件一次分配连续范围，事务 rollback 不留事件；严禁持 event_cursor 锁执行 HTTP/文件 I/O。通知只在 commit 后可见。正常 prune 保留游标计数；恢复旧 DB 时必须旋转 epoch，旧客户端不可继续使用旧游标。水位检查必须与 replay 使用一致快照。epoch 已纳入正式迁移，原始 schema.sql 保留历史基线。

## 4. 参考与 POC

[WHATWG SSE](https://html.spec.whatwg.org/multipage/server-sent-events.html)、[MDN SSE](https://developer.mozilla.org/en-US/docs/Web/API/Server-sent_events/Using_server-sent_events)、[FastAPI SSE](https://fastapi.tiangolo.com/tutorial/server-sent-events/)。FastAPI SSE 原生支持依赖锁定版本；也可使用合规 streaming response 实现，实际 Nginx/proxy 与浏览器测试为门槛。
