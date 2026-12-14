# POC-03 抖音 UID 状态优先链路

- 日期：2026-12-14（Asia/Shanghai）
- 决策：ADR-029
- 范围：POC 离线实现与正式设计同步
- 真实平台访问：无

## 链路

```text
抖音主页 sec_uid
→ 首方主页资料保存数字 platform_user_id
→ check_user_live_status(user_id)
   ├─ OFFLINE：web_rid 可空，继续轮询
   ├─ UNKNOWN：有限退避
   └─ LIVE：取得当次 provider_room_id
→ room/reflow/info(provider_room_id)
→ 校验 room id + owner.sec_uid
→ 保存/确认长期 web_rid
→ web/enter(web_rid)
→ 校验 provider_room_id + owner.sec_uid + LIVE + 媒体候选
→ 录制
```

## 实现

- `douyin_web.py` 新增 `DouyinUserLiveStatus`、`DouyinLiveRoomIdentity` 及严格响应解析。
- 数字 UID 状态响应的用户 ID 必须匹配；LIVE 必须提供 `room_id`。
- reflow 返回的房间 ID 必须等于状态响应的 `provider_room_id`，owner `sec_uid` 必须等于目标。
- `stage_b2.py` 的抖音 `bind` 允许 `web_rid=null`；开播后才通过 reflow 写入/更新绑定。
- `record`/`discover` 先查数字 UID 状态，再经 reflow 取得 `web_rid`，最后进入既有
  `web/enter` 录制通道。
- `web/enter` 的 `provider_room_id` 与 reflow/status 不一致时禁止录制。

## 检查

```text
.venv/bin/ruff check finintel_poc03 tests
exit=0

.venv/bin/ruff format --check finintel_poc03 tests
exit=0

.venv/bin/mypy
exit=0

.venv/bin/pytest -q
exit=0
result=149 passed, 5 skipped, 15 subtests passed

poc/POC-03/.venv/bin/python scripts/validate_final_design.py
exit=0
```

5 个跳过项均为宿主缺少 Playwright Chromium；真实平台 UID 状态、reflow 和
`web/enter` 复验尚未执行。

后续真实复验 `cap02-uid-status-user-20261214-1455` 已取得数字 UID
`1842377753107949`，但状态响应未包含目标用户，按 `UNKNOWN` 停止；详见
`../cap02-uid-status-real-run-20261214-1455/`。

第二个目标复验 `cap02-uid-status-live-user-20261214-1508` 已完整通过数字 UID 状态、
reflow、`web_rid`、`web/enter` 和 5 分钟 HLS；第一次 CDN 断流失败后顺序重试成功。
详见 `../cap02-uid-status-live-real-run-20261214-1508/`。

## GitHub 参考

`Johnserf-Seed/f2@f6be8c0ffba9a127075bbeafe4838716650b6325`（Apache-2.0）：

- 数字 UID 直播状态接口；
- 状态响应中的当次 `room_id`；
- `room_id` reflow 返回 `owner.web_rid`；
- `web_rid` 进入 `web/enter`。

仅参考接口字段和调用顺序，不复制源码、签名实现或运行时依赖。

## 未完成

- 新的显式真实平台授权窗口；
- 真实主页数字 UID、UID 状态、room reflow、`web_enter_uses_web_rid` 连续复验；
- 正式 M1-01 数据库字段、OpenAPI、Collector 30 秒调度和退避；
- 正式 M1-02 轮询与录制任务状态机。
