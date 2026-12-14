# POC-03 抖音 UID 状态响应诊断 v1

- 日期：2026-12-14（Asia/Shanghai）
- 决策：ADR-029
- 范围：离线代码、契约和测试
- 真实平台访问：无

## 目的

首次 ADR-029 真实复验只保留“响应中没有目标用户”的脱敏摘要，无法区分：

1. 响应结构正常，但接口只返回当前直播中的用户；
2. 带登录 Cookie 的请求上下文导致空结果；
3. `status_code`、`data` 或 `user_live` 等结构真正发生变化。

本版本增加固定的脱敏响应结构指纹和可选 Cookie 上下文对照，不保存原始响应。

## 状态响应指纹

`DouyinUserLiveStatusShape` 只记录：

- 顶层字段名；
- `status_code`；
- `data` 的 JSON 类型和分组数量；
- 有效/无效分组和 `user_live` 条目数量；
- 是否出现目标数字 UID、`live_status` 和 `room_id` 的布尔结果；
- `EXPECTED_USER_PRESENT`、`TARGET_ABSENT` 或 `STRUCTURE_INVALID` 分类。

不会记录目标记录以外的 UID、昵称、Room ID 值、Cookie、签名或原始响应。

## 错误语义

- 结构有效但没有目标记录：`TARGET_ABSENT`，平台状态仍为 `UNKNOWN`。
- `status_code`、`data` 或分组结构异常：`SCHEMA_CHANGED`，平台状态仍为 `UNKNOWN`。
- 平台非零业务码：`PLATFORM_UNAVAILABLE`，平台状态仍为 `UNKNOWN`。
- 目标记录明确返回 `live_status=0`：`OFFLINE`。

`TARGET_ABSENT` 不会被直接映射为 `OFFLINE`。只有后续同窗口对照和接口语义确认后，才可
改变该结论。

## Cookie 上下文对照

下一次明确授权的诊断运行可设置：

```bash
POC03_DOUYIN_STATUS_COOKIE_COMPARE=1
```

启用后，状态和 reflow 各增加一次不带登录 Storage State 的 BrowserContext 请求，并记录：

- 两种上下文的脱敏结构指纹；
- 目标用户是否出现、`live_status` 是否一致；
- room ID、owner 身份和 `web_rid` 是否一致；
- 对照请求是否出错。

Cookie 对照请求出错只记录错误类型，不替代主状态请求，也不会解除录制安全门禁。

## 离线检查

```text
.venv/bin/ruff check finintel_poc03 tests
exit=0

.venv/bin/ruff format --check finintel_poc03 tests
exit=0

.venv/bin/mypy
exit=0

.venv/bin/pytest -q
exit=0
result=170 passed, 5 skipped, 15 subtests passed

poc/POC-03/.venv/bin/python scripts/validate_final_design.py
exit=0
```

5 个跳过项仍为宿主缺少 Playwright Chromium 的既有测试。

## 判定边界

- 本证据只证明诊断、错误分类和脱敏逻辑通过离线测试。
- 不证明抖音“无目标记录”等于 `OFFLINE`。
- 不改变第二次 ADR-029 完整真实录制的既有结果。
- 下一次真实复验仍需新授权窗口，并应提供同一窗口内的已开播和明确未开播对照目标。
