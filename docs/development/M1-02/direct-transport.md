# 抖音受控签名直连离线实施记录

日期：2026-12-19。决策见 [ADR-102](../../adr/ADR-102.md)，状态为 accepted；离线实现与回归完成，真实自然开播复验待进行。

## 改动范围

- 正式后端加入审计改写的纯 Python `a_bogus`，上游为 MIT `DouyinLiveRecorder@f731dd28` 的 `src/ab_sign.py`，文件 SHA-256 与 ADR-023 审计版本一致；SM3 使用锁定 `cryptography`。
- 私有出口只对状态、reflow、`web/enter` 三条固定官方只读 GET 开放直连参数集合；保留 HTTPS、公网 DNS、数值地址、对端、超时、大小和并发检查。直连响应不回传 `Set-Cookie` 或挑战票据。
- Collector 优先使用与 `profile/self` 解耦的短期直连传输租约。`VALID` 或先前临时 `UNKNOWN` 可签发；`EXPIRED`、`REVOKED`、密文不可读、撤销或更换立即阻断。直连失败按固定原因回退官方只读页面，429、5xx 和明确凭证失效不扩大请求。
- 直播监控读取、重新取流与在录续租共用该传输租约；身份页慢请求使用独立锁，不占用直连，也不阻塞 Collector 启动。B 站、扫码、本人验证、头像、昵称、媒体 relay、绑定、场次、归档和回放保持原语义。

## 离线验证

- `ruff check backend/src backend/tests`：退出 0。
- `mypy`（`backend/src` 194 个文件）：退出 0。
- `pytest -q backend/tests --ignore=backend/tests/integration`：`730 passed, 1 warning`；警告来自现有 FastAPI 测试依赖提示。
- `pytest -q` 直连、网关、授权恢复与自动录制四个定向文件：`160 passed`。
- `bash scripts/test_m101_db.sh`：一次性 PG17 集成 `11 passed`，同时验证迁移、Alembic check、角色权限、授权宽限与新增直连 `UNKNOWN` LIVE/OFFLINE 样本。
- `git diff --check`：退出 0。

未访问真实抖音账号，也未主动制造平台风控。真实平台是否接受三条本地签名、回退是否命中、自然开播与下播能否完成同一场录制，必须由下一场自然直播验收；在此之前不把 Mock、签名向量或离线解析当成真实平台通过。

## 回滚

无迁移、无公开 API 改动。业务空闲时把 `FININTEL_DOUYIN_TRANSPORT` 设为 `browser` 或恢复旧 Collector 镜像即可回到授权页面主路径；保留凭证密文、监控记录、会话与媒体。
