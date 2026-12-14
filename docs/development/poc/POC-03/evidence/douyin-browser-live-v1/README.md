# POC-03 抖音授权 BrowserContext 直播取流证据

- 日期：2026-12-14（Asia/Shanghai）
- 决策：ADR-026
- 范围：POC 离线实现与契约测试
- 真实平台访问：无

## 当前通道

B站直播：

```text
标准 room_id
→ 授权 BrowserContext.request
→ getRoomPlayInfo
→ UID/live_status/媒体候选校验
```

抖音直播：

```text
长期 web_rid
→ 授权 Chromium 打开 live.douyin.com/<web_rid>
→ 平台页面产生 /webcast/room/web/enter/
→ 只截取该精确路径 2xx JSON
→ sec_uid/status/stream_url/ORIGIN 校验
```

## 安全边界

- 不解析直播 DOM；
- 不监听推荐流、遥测或平台写操作；
- 页面 context 阻断媒体资源；
- 不记录 Cookie、完整签名 query 或媒体 URL；
- 只记录是否观察到 `a_bogus`；
- 取得 JSON 后媒体仍由本地 relay 和单个 FFmpeg 输入处理。

## 测试

```text
ruff check: PASS
mypy: PASS, 44 source files
pytest: 138 passed, 5 skipped, 15 subtests passed
```

新增覆盖：

- 只接受精确 `/webcast/room/web/enter/` 响应；
- 记录 `BROWSER_RESPONSE_INTERCEPTION`；
- Chromium 用于抖音直播取流；
- 页面签名存在时记录 `a_bogus_present=true`；
- `web_rid` 与 `provider_room_id` 分离；
- 页面无响应时显式失败，不解析 DOM。

## 未完成

- ADR-026 代码版本尚未执行新的真实授权复验。
- 需要真实确认页面会自然产生 `web/enter`，且 HLS/FLV 经过 relay 后可被 FFmpeg 连续录制。
- 正式 M1-02 的并发 context 限制、超时和恢复策略仍待实现。
