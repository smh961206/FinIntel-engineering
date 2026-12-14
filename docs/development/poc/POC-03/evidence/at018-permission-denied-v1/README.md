# AT-018 权限拒绝离线证据 V1

- 日期：2026-12-14（Asia/Shanghai）
- 范围：公用目标场景下的 403 错误映射、授权会话失败隔离、旧密文不覆盖
- 决策：ADR-032 取消真实 403、独立身份和受限目标验收门槛
- 真实平台访问：无
- 真实凭证：未读取

## 验证行为

1. HTTP 403 映射为 `PERMISSION_DENIED`，不映射为 `AUTH_EXPIRED` 或 `OFFLINE`；
2. 权限拒绝只要求 `PERMISSION_REVIEW`，不要求重新扫码；
3. 已保存加密会话验证时遇到 403，不会调用二维码授权回调；
4. 403 中断后，原加密状态文件逐字节不变，仍可正常解密；
5. 现有 401 路径仍保持 `REQUIRE_RESCAN`，并沿用单飞扫码与扫码失败保留旧状态测试。

## 实际命令与结果

在 `poc/POC-03` 执行：

```text
./.venv/bin/pytest -q \
  tests/test_errors.py::ErrorClassificationTests::test_permission_denial_requires_review_without_rescan_or_offline \
  tests/test_platform_session.py::test_permission_denial_does_not_trigger_qr_or_replace_saved_state
2 passed in 0.18s

./.venv/bin/pytest -q tests/test_errors.py tests/test_platform_session.py
16 passed in 0.23s

./.venv/bin/ruff check finintel_poc03 tests
All checks passed!

./.venv/bin/ruff format --check finintel_poc03 tests
52 files already formatted

./.venv/bin/mypy
Success: no issues found in 52 source files
```

初次完整宿主回归得到 `192 passed, 6 skipped, 15 subtests passed, 1 failed`。唯一失败为
`test_retry_after_can_extend_the_regular_poll_interval` 的测试策略配置，与 AT-018 的
两个新增断言无关。

随后 CAP-02 直播监控增量将该测试的 `retry_max_s` 明确设为 60 秒，并重新执行完整回归：

```text
./scripts/poc03_code_checks.sh
exit=0
201 passed, 7 skipped, 15 subtests passed
```

该修正只恢复全量回归为绿色，不改变 AT-018 的 403 失败关闭语义。ADR-032 随后取消真实
403 验收门槛，真实授权失效继续由 401、平台明确失效或主动撤销验证。

## 未验证

- 没有访问真实 B站或抖音接口。
- 没有构造真实 403，也没有使用或破坏主账号的授权。
- 正式 M1-01 的数据库 CAS、AuthSession 单飞 API、UI 权限提示仍未实现。

业务仅处理公开可访问目标，真实 403 不作为验收门槛。403 的离线失败关闭语义继续保留；
真实授权失效由 401、平台明确登录失效或主动撤销验证。
