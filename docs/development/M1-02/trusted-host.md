# 抖音受信 CDN 主机标签校验调整

2026-12-19。决策见 [ADR-108](../../adr/ADR-108.md)。本条只调整常态抖音受信跳转的主机标签语法，不修改 B 站、首次试录、路径、端口、DNS、TLS 或对端规则。

## 对照结论

本机 `DouyinLiveRecorder@f731dd283fa3035695d809e9829a56c90ac959af` 的直播下载入口 `main.py::direct_download_stream` 直接使用 `httpx.Client.stream(..., follow_redirects=True)`，没有检查 CDN 标签的字符、首尾连字符、长度或 TLD 格式。FinIntel 的授权来源链限制、逐跳 HTTPS、公网 DNS、固定数值地址、证书和实际对端校验继续保留。

## 实现

- `trusted_cdn=True` 的抖音主机不再经过 RFC 主机名正则；非空主机直接进入系统解析、TLS 和实际对端验证。
- 空主机、用户信息、IPv4/IPv6 字面量、非 443 端口仍以固定分类拒绝；FLV 路径、非空查询串、URL 长度、降级和跳转循环限制不变。
- B 站和其他受信平台继续使用原标签规则及细分拒绝分类。

## 验证

- `backend/.venv/bin/pytest -q backend/tests/test_auto_capture.py backend/tests/test_bili_trial.py --tb=short`：162 passed。
- `backend/.venv/bin/pytest -q backend/tests --ignore=backend/tests/integration --tb=short`：744 passed，1 条 FastAPI 测试依赖弃用警告。
- `cd backend && .venv/bin/mypy src`：195 个源文件通过。
- Ruff 检查与格式检查：通过。

尚未在下一场真实自然直播中确认该规则修正确实命中原 `HOST_LABEL` 场景。
