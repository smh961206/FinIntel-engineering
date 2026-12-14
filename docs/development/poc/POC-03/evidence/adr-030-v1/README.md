# POC-03 ADR-030 状态映射实现 v1

- 日期：2026-12-14（Asia/Shanghai）
- 决策：ADR-030，已获用户批准
- 范围：POC-03 离线实现、契约和测试
- 真实平台访问：无；使用同日双目标真实对照证据作为语义输入

## 生效语义

抖音数字 UID 状态响应满足以下全部条件时映射 `OFFLINE`：

- `status_code=0`；
- `data` 为数组；
- 至少一个结构有效的 `user_live` 分组；
- 所有分组和用户条目结构有效；
- 目标数字 UID 不存在。

目标记录存在且 `live_status=0` 同样映射 `OFFLINE`。目标记录为 `live_status=1` 时必须
提供有效 `provider_room_id` 并继续 reflow。

以下情况保持 `UNKNOWN` 或对应错误：

- 空 `data`；
- `data` 非数组或分组/条目损坏；
- 目标字段无效；
- 网络、鉴权、风控或非零业务码。

`OFFLINE/UNKNOWN` 均不执行 reflow、`web/enter` 或录制，也不清空已有 `web_rid`。

## 实现

- `DouyinUserLiveStatus.record_present` 区分明确记录与目标缺失推导；
- 有效空分组返回状态 `0`、`record_present=false`；
- 空 `data` 仍返回 `TARGET_ABSENT`，不进入 `OFFLINE` 映射；
- `bind` 输出 `provider_state=OFFLINE`；
- `discover` 的 `NOT_LIVE` 失败证据记录 `provider_state=OFFLINE`；
- 已知 `web_rid` 在未开播时保持不变。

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
result=179 passed, 6 skipped, 15 subtests passed

poc/POC-03/.venv/bin/python scripts/validate_final_design.py
exit=0
```

6 个跳过项均为宿主缺少 Playwright Chromium 的既有测试。

## 边界

- 本增量不重新声明已完整体验抖音录制；录制链路的既有真实证据不变。
- 生产 M1-01/M1-02 仍需按批准语义实现持久状态机、API/UI 和数据库契约。
- 空 `data` 是否也代表未开播仍未得到独立样本，继续 `UNKNOWN`。
