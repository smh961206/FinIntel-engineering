# 双平台受信 CDN 主机标签校验调整

2026-12-19。抖音决策见 [ADR-108](../../adr/ADR-108.md)，B 站决策见 [ADR-109](../../adr/ADR-109.md)。本条只调整常态受信主机的标签语法，不修改首次试录、路径、端口、DNS、TLS 或对端规则。

## 对照结论

本机 `DouyinLiveRecorder@f731dd283fa3035695d809e9829a56c90ac959af` 的抖音及 B 站直播最终都进入 `main.py::direct_download_stream`，直接使用 `httpx.Client.stream(..., follow_redirects=True)`，没有检查 CDN 标签的字符、首尾连字符、长度或 TLD 格式。FinIntel 的授权来源链限制、逐跳 HTTPS、公网 DNS、固定数值地址、证书和实际对端校验继续保留。

## 实现

- `trusted_cdn=True` 的抖音与 B 站主机不再经过 RFC 主机名正则；非空主机直接进入系统解析、TLS 和实际对端验证。
- 空主机、用户信息、IPv4/IPv6 字面量、非 443 端口仍以固定分类拒绝；FLV 路径、非空查询串、URL 长度、降级和跳转循环限制不变。
- B 站和抖音的首次试录与未受信候选继续使用原标签规则。

## 验证

- `backend/.venv/bin/pytest -q backend/tests/test_auto_capture.py backend/tests/test_bili_trial.py --tb=short`：162 passed。
- 完成双平台统一后，`test_auto_capture.py`、`test_bili_trial.py`、`test_bili_sources.py`：191 passed。
- `backend/.venv/bin/pytest -q backend/tests --ignore=backend/tests/integration --tb=short`：744 passed，1 条 FastAPI 测试依赖弃用警告。
- `cd backend && .venv/bin/mypy src`：195 个源文件通过。
- Ruff 检查与格式检查：通过。

尚未在下一场真实自然直播中确认该规则修正确实命中原 `HOST_LABEL` 场景。

## 发布

2026-12-19 19:34 发布 `data/releases/direct108-8O2Eqa`，以 `direct107-jDf5wZ` 为基线分别只替换 Collector 与媒体出口的 `bili_media.py`。媒体出口实例由 `152a7b45de25` 变为 `a130fa83cc92`，Collector 由 `213df1106729` 变为 `3e8fe25fffd2`；其余 API、DB、Scheduler、Web、Worker 实例未变。两个文件摘要与提交 `eea055a` 一致，七个常驻服务健康，Collector 授权通道 `ready`。

两次只读门禁均为 `protected_nonexempt=0`、`exempt=0`、`total=0`。未进行数据库迁移。回退时在业务空闲后恢复 `direct107-jDf5wZ/{auth-egress,collector}-src` 并仅重建对应服务。真实自然直播复验仍待完成。

## B 站统一发布

2026-12-19 19:55 发布 `data/releases/direct109-t1AqVv`，以 `direct108-8O2Eqa` 为基线仅替换 Collector 与媒体出口的 `bili_media.py`。媒体出口由 `a130fa83cc92` 变为 `5e1342c5783d`，Collector 由 `3e8fe25fffd2` 变为 `99644d145462`；其余五个常驻服务实例未变。两份文件摘要一致，七个常驻服务健康，Collector 授权通道 `ready`。部署前与 Collector 更新前门禁均为零对象，无迁移。回退时恢复 `direct108-8O2Eqa/{auth-egress,collector}-src` 并仅重建对应服务。
