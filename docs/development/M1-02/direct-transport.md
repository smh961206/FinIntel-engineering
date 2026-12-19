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

## 2026-12-19 19:04 发布

- 发布目录 `data/releases/direct102-Vz2LL9`。Collector 以 `retry-unlimited-888305f/collector-src` 为基线，仅叠加 ADR-102 的 `app_runtime.py`、`auth/browser.py`、`auth/douyin_ab_sign.py`、`auth/douyin_direct.py`、`auth/gateway.py`、`auth/platform_sessions.py`、`collection/live_poll.py` 和 `entrypoints/auth_collector.py`；授权出口以 `redirectdot-OdjYol/auth-egress-src` 为基线，仅叠加 `auth/gateway.py`。快照文件摘要与提交 `cb34da6` 对应文件逐字节一致，导入检查退出 0。
- 部署前执行只读保护门禁：第一次检查 `protected_nonexempt=0`、`exempt=1`，唯一命中为允许豁免的申明辉抖音直播监控，账号 `web_rid=15600057606`，游标 `UNKNOWN / OFFLINE`；授权出口更新后、Collector 重建前再次检查为 `protected_nonexempt=0`、`exempt=0`、`total=0`。没有受保护的直播会话、录制运行或有效租约。
- 先更新授权出口，再更新 Collector，均使用 `up -d --no-deps --no-build --pull never --wait --wait-timeout 95`。授权出口实例由 `3b7aad89e8c6` 变为 `2216bcf441dc`，Collector 由 `5ec6446283d6` 变为 `9d9695f00b2c`；其余 API、DB、Scheduler、Web 和 Worker 五个常驻服务实例编号未变化。七个常驻服务均健康，Collector 授权通道检查返回 `ready`。
- 运行挂载为 `direct102-Vz2LL9/{collector,auth-egress}-src:/app/src:ro`，Collector 实际配置 `FININTEL_DOUYIN_TRANSPORT=direct`，容器内九个发布文件摘要与快照一致。无数据库迁移、无公开 API/Web 改动、无一次性人工复核参数。
- 本次发布只完成运行部署。下一场自然直播需只读确认直连状态、自动建场、取流、断线续租、自然下播与归档；`douyin_direct_transport_102` 继续保持 `in_progress`。

## 2026-12-19 真实 reflow 业务失败修正

19:40 真实申明辉抖音场次中，直连 `reflow` 以 `reason=business` 回退官方页面，`status` 与 `enter` 未报同类回退。对照 `DouyinLiveRecorder@f731dd28` 后确认 app 参数还包含固定 `verifyFp` 与 `version_code=99.99.99`；已按 [ADR-111](../../adr/ADR-111.md) 仅为该固定端点补齐并将其写入精确参数白名单。真实平台接受度仍待下一场自然开播验证。

2026-12-19 19:56 随 `data/releases/endfix110-JvyyaP` 发布 Collector 与媒体出口，实例分别更新为 `1e437d4aa68f`、`f20fb7c03ec3`。离线参数与白名单回归通过，未主动触发真实平台请求。

## 回滚

无迁移、无公开 API 改动。业务空闲时可将 `FININTEL_DOUYIN_TRANSPORT` 设为 `browser`，或把授权出口源码恢复为 `redirectdot-OdjYol/auth-egress-src`、Collector 源码恢复为 `retry-unlimited-888305f/collector-src` 并仅重建这两个服务；保留凭证密文、监控记录、会话与媒体。
