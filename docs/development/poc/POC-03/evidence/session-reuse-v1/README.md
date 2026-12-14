# POC-03 平台会话复用离线证据

- 日期：2026-12-14（Asia/Shanghai）
- 范围：离线、本地 Fake/临时密文
- 真实平台访问：无
- 真实凭证：未读取

## 行为

Stage B2/B3 用户执行入口默认先检查同一平台、同一 `credential-id` 的加密 Storage State：

1. 状态有效：直接复用，不生成二维码；
2. 状态缺失、平台返回 `AUTH_EXPIRED` 或密文无法解密：进入扫码；
3. 暂时性网络错误、权限不足：不触发扫码；
4. 扫码完整成功后才原子写入新密文，失败保留旧状态；
5. 同一凭证的检查与扫码使用文件锁串行化。

`POC03_AUTO_LOGIN=0` 或 Python 参数 `--no-auto-login` 可显式关闭自动扫码。

## 实际命令与结果

在 `poc/POC-03` 使用已有 `.venv`：

```text
./.venv/bin/ruff check finintel_poc03 tests
All checks passed!

./.venv/bin/ruff format --check finintel_poc03 tests
42 files already formatted

./.venv/bin/mypy
Success: no issues found in 42 source files

./.venv/bin/pytest -q
128 passed, 5 skipped, 15 subtests passed in 27.91s
```

完整 pytest 需要本机 `127.0.0.1` 回环端口；首次在受限沙箱中执行时，31 个 setup error 和
6 个 failure 均为 `PermissionError: Operation not permitted`。在仅放开本机回环端口后，
上述完整结果通过，未访问真实平台。

5 个跳过项均为本机 Playwright Chromium 不可用，不是新增会话路径的断言失败。

## 覆盖

- 有效密文直接复用且不调用扫码回调；
- 缺失状态扫码后加密保存；
- 已保存状态过期后扫码替换；
- 扫码失败保留上一份密文；
- 扫码后新状态复验失败时恢复上一份密文；
- 网络错误不误触发扫码；
- 密文损坏时允许扫码恢复；
- B2/B3 自动登录分支均传入校验和扫码回调；
- 两个并发引导任务只执行一次扫码，另一任务复用结果；
- 登录入口复用有效状态时输出 `auth_source=STORED`；
- 数据类 `repr` 不包含 Storage State Cookie。

## 未测

- 本次未调用真实 B站/抖音登录页或数据接口；
- 本次未验证平台自然过期后的真实扫码恢复；
- 正式产品的数据库凭证 revision/CAS 和 Web 登录界面仍属于 M1-01。
