# CAP-02 直播监控状态机离线证据 V1

- 日期：2026-12-14（Asia/Shanghai）
- 范围：POC-03 持续直播检测状态机、单账号轮询约束和离线故障语义
- 真实平台访问：无
- 结论：离线监控语义通过；后续真实 B站持续检测与录制证据已完成 CAP-02 POC 收口

## 已实现

- POC CLI 新增 `--mode monitor`，启动时只解析一次目标身份，之后按策略轮询直播状态；
  LIVE 时调用现有授权取流和录制链路，并持续写入 `{platform}-live-monitor.json`。
- 同一 `provider_session_id` 只允许一次录制尝试；失败也不在同一会话内自动重复启动
  FFmpeg。会话 ID 改变后才允许新录制。
- 默认 30 秒轮询间隔，同一账号同一时刻最多一个在途状态请求。
- `LIVE` 首次观察建立活动会话；`provider_session_id` 改变时产生独立的新会话，
  不复用旧会话。
- 短暂 `OFFLINE` 只把会话标为 `INTERRUPTED`；必须连续取得 120 秒明确 `OFFLINE`
  才结束会话。
- `UNKNOWN`、鉴权、网络、限流和风控错误不会映射为下播，也不会结束活动会话；
  `UNKNOWN` 会中断连续下播确认计数。
- 重试间隔不小于常规轮询间隔，并受 `Retry-After` 和最大间隔限制。
- 抖音 UID 状态优先链路允许 `web_rid` 尚未解析：LIVE 快照可用
  `provider_session_id`，OFFLINE/UNKNOWN 快照允许 `web_rid=null`。
- 最近秩 P95 请求延迟统计已实现，但本地 Fake 样本不能替代真实平台开播检测 P95。

## 验证

```text
./scripts/poc03_code_checks.sh

uv lock --check: exit=0
Ruff check: exit=0
Ruff format --check: exit=0; 51 files already formatted
mypy strict: exit=0; no issues in 51 source files
pytest: exit=0; 202 passed, 7 skipped, 17 subtests passed
```

7 个跳过项均为宿主缺少 Playwright Chromium 的既有测试。

## 已有真实证据

同日已有单目标真实证据证明：

- B站 FLV/HLS 各 5 分钟录制；
- 抖音数字 UID 状态、reflow、长期 `web_rid`、`web/enter` 和 HLS 5 分钟录制；
- 已开播/未开播目标在同一授权窗口下的脱敏结构对照。

## 未验证

- 真实平台从 OFFLINE 到 LIVE 的连续轮询和 P95 检测延迟；该指标属于 NFR-01/M5-03。
- 真实 `provider_session_id` 改变后新建会话，以及 120 秒真实下播确认。
- POC `monitor` 在发现 LIVE 后同步执行录制，录制期间同一循环暂停状态查询；正式采集需要
  M1-02 的独立 Supervisor 和子进程监管来保持监控与录制隔离。
- 正式持久会话、数据库 fencing、采集 Supervisor、API/UI 和任务调度；这些属于
  M1-01/M1-02，当前依赖尚未满足。

本证据只证明离线监控组件；真实 POC 结论见
`../cap02-monitor-bilibili-real-20261214-1621/`。
