# POC-03 抖音先解析 web_rid 再查询开播状态

- 日期：2026-12-14
- 决策：ADR-027
- 范围：POC-03 离线实现与契约测试
- 真实平台访问：无

## 实现顺序

```text
sec_uid
→ 授权主页首方资料/当前直播入口
→ 取得并校验长期 web_rid
→ binding_state=VERIFIED
→ 使用已取得 web_rid 打开直播页
→ 截取 web/enter JSON
→ provider_state=LIVE/OFFLINE/UNKNOWN
```

## 行为约束

- 取得合法 `web_rid` 后，后续状态查询失败不得清空绑定。
- 取得 `web_rid` 后先写入绑定证据，再启动状态查询；状态查询进程中断也不会丢失长期绑定。
- 未开播、`web/enter` 缺失、网络/鉴权/页面异常均只把当前状态置为 `UNKNOWN`。
- `status=0` 时绑定保持 `VERIFIED`，当前状态为 `OFFLINE`。
- `status=2` 时才允许继续解析媒体。
- owner `sec_uid` 明确不匹配时绑定为 `INVALID`。
- `provider_room_id` 只属于当次直播会话，不写回长期 `web_rid`。

## 测试

- 定向测试断言调用顺序严格为 `web_rid → persist → status`。
- 状态查询为空时保留 `web_rid`、`binding_state=VERIFIED`、`provider_state=UNKNOWN`。
- `status=0` 时保留绑定并返回 `provider_state=OFFLINE`。
- 完整回归：

```text
Ruff: PASS
Ruff format: PASS
mypy strict: PASS
pytest: 140 passed, 5 skipped, 15 subtests passed
```

5 个跳过项均为宿主机未安装 Playwright Chromium；未执行真实平台请求。

## 相关文件

- `poc/POC-03/finintel_poc03/stage_b2.py`
- `poc/POC-03/tests/test_stage_b2.py`
- `docs/adr/ADR-027.md`
- `docs/architecture/live-room-binding-v2.md`
