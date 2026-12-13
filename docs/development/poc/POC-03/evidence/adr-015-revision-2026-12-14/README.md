# ADR-015 2026-12-14 修订离线证据

- 范围：平台采集取消请求预算和主机白名单后的离线回归
- 真实平台访问：无
- 外部付费接口：无
- 合成媒体门禁：PASS

## 实际命令

```bash
poc/POC-03/.venv/bin/ruff check poc/POC-03/finintel_poc03 poc/POC-03/tests
poc/POC-03/.venv/bin/ruff format --check poc/POC-03/finintel_poc03 poc/POC-03/tests
poc/POC-03/.venv/bin/mypy --strict poc/POC-03/finintel_poc03 \
  poc/POC-03/tests/test_live_recorder.py
poc/POC-03/.venv/bin/pytest -q
cd poc/POC-03
.venv/bin/python -m finintel_poc03.media_fixture_gate \
  --output ../../docs/development/poc/POC-03/evidence/adr-015-revision-2026-12-14
```

## 实际结果

- Ruff check：PASS
- Ruff format：PASS
- mypy strict：PASS
- pytest：`63 passed, 5 skipped, 15 subtests passed`
- 跳过项：5 个历史预算守卫 Playwright 用例，本机未安装对应 Chromium
- 合成媒体：`PASS`
- 请求额度：`null`
- 主机白名单：`null`
- DNS 解析结果固定到实际 HTTP/HTTPS 连接，连接后不重新按主机名解析：PASS（离线代码测试）
- 单 loopback 上游：PASS
- FFmpeg stream copy、60 秒视频分片、6 秒 TS Spool、独立 16 kHz/Mono/PCM16 Worker：PASS
- 媒体字节：`5,218,954`

## 未验证

- 未访问 B站、抖音或其他真实平台。
- 未验证真实 CDN 重定向、真实断流、权限失效或 15 分钟录制。
- 合成媒体 PASS 不得外推为 POC-03 整体 PASSED。

## 共同授权信封修订补充（2026-12-14）

在第一版“无预算/无白名单”修订后，又完成 POC-03 Stage B2/B3 共同授权信封及执行器门禁
修正。没有访问真实平台。

### 实际命令

```bash
poc/POC-03/.venv/bin/ruff check poc/POC-03/finintel_poc03 poc/POC-03/tests
poc/POC-03/.venv/bin/ruff format --check poc/POC-03/finintel_poc03 poc/POC-03/tests
poc/POC-03/.venv/bin/mypy --strict poc/POC-03/finintel_poc03 poc/POC-03/tests
cd poc/POC-03
.venv/bin/pytest -q
.venv/bin/python -m finintel_poc03.media_fixture_gate \
  --output /tmp/finintel-poc03-adr015-shared-envelope-gate
```

### 实际结果

- Ruff check/format：PASS
- mypy strict：PASS（34 source files）
- pytest：`66 passed, 5 skipped, 15 subtests passed`
- 新增覆盖：有界 API 重定向、跨 origin 凭证剥离、900 秒录制参数、顺序媒体重连、
  并发上游拒绝
- 合成媒体门禁：PASS
- 真实平台：未访问

### 未测事项

- 真实平台 API 是否发生重定向及其跳数。
- 真实断流后的连续重连、真实 HLS 分片、15 分钟长样本。
- 用户对共同授权信封的批准；批准前 POC-03 仍不得访问真实平台。
