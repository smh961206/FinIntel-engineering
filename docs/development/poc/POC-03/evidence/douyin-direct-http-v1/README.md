# ADR-023 抖音 `web/enter` 纯 HTTP 直连离线证据

- 日期：2026-12-14
- 范围：离线实现、签名回归和安全边界
- 真实平台请求：未执行
- Chromium 参与 `web/enter`：否

## 实现结论

- Cookie 直接从解密后的 Storage State 字典读取，不再启动 Playwright 获取 Cookie；
- `web/enter` 由普通 HTTP 请求发送，不监听页面响应；
- 此限制只针对直播流；B站和抖音作品获取仍使用授权 Chromium；
- `a_bogus` 使用本地纯 Python 实现，SM3 使用已锁定的 `cryptography`；
- 第三方算法固定到
  `ihmily/DouyinLiveRecorder@add187f8d8c7ff7d231fcbee45cbb4f1ed247d3a`
  的 `src/ab_sign.py`，源文件 SHA-256 为
  `3bae4e46e405206357107c15a516f305c635de2b49dff145d41643d5e8e8ad68`；
- MIT 许可和修改说明登记在 `THIRD_PARTY_NOTICES.md` 与
  `licenses/DouyinLiveRecorder-MIT.txt`；
- golden fixture 与固定上游输入在同一时间戳下生成完全相同的签名。

## 验证命令与结果

```text
cd poc/POC-03
.venv/bin/ruff check .
# exit 0

.venv/bin/ruff format --check .
# exit 0；44 files already formatted

.venv/bin/mypy
# exit 0；44 source files，无错误

.venv/bin/pytest -q
# exit 0；136 passed, 5 skipped, 15 subtests passed

python scripts/validate_final_design.py
# exit 0；Backlog DAG、45 AT、34 UI、24 ADR 与 progress 静态一致性通过
```

5 个跳过项均为本机缺少 Playwright Chromium 的既有测试。ADR-023 新增的
`test_douyin_ab_sign.py`、Cookie 无浏览器读取测试和纯 HTTP 请求测试均实际执行通过。

## 未验证

- 当前抖音平台是否仍接受该版本 `a_bogus`；
- 真实 Cookie 下 `web/enter` 的风控、空响应和 media candidate；
- 真实 FLV/HLS 录制；
- linux/amd64、72 小时稳定性。

以上项目必须取得新的明确平台授权后执行，不能复用历史 Chromium 页面截获结果冒充本通道
真实通过。
