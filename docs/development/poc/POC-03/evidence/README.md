# POC-03 证据索引

> 2026-12-14 ADR-015 修订后，`stage-b/request-budget.json`、`stage-b1*` 及
> `stage-b2-reauthorization` 中的请求额度和主机白名单记录均为历史证据。新 Stage B2/B3
> 不再使用预算账本或逐域名白名单；本次修订的离线回归见
> `adr-015-revision-2026-12-14/`。

- `stage-a-summary.json`：阶段A离线检查和真实能力阻塞汇总。
- `container-summary.json`：非root、只读根、无网络容器中的 Ruff/mypy/pytest 和契约结果。
- `browser-smoke.json`：Playwright/Chromium sandbox 本地内容启动证据。
- `offline-contract-results.json`：两个平台 Fake Adapter、错误、链接和矩阵结果。
- `bilibili.capability-matrix.*`、`douyin.capability-matrix.*`：独立平台能力矩阵；真实能力为 BLOCKED/NOT_TESTED。
- `reference-audit.json`：三个参考仓库的 license/复用门禁。
- `image-environment.json`：Pinned base、镜像 ID、Python/Playwright/Chromium 版本。
- `real-authorization-blocker.json`：阶段B缺失授权字段和阻塞原因。
- `pytest.txt`、`ruff*.txt`、`mypy.txt`：容器内原始工具输出。
- `host-code-checks.txt`、`contract-regression.txt`、`commands.txt`：宿主回归和命令记录。
- `security-scan.txt`：可执行代码的 shell/TLS/sandbox/secret 模式扫描。
- `container.stdout.log`、`container.stderr.log`：容器运行日志。
- `stage-b/`：用户授权后的真实平台脱敏证据、请求预算、能力矩阵和最终镜像安全门禁。
- `stage-b1/`：请求预算守卫、并发/重定向/媒体/Fail Closed 故障注入及跨容器重启证据。
- `stage-b2/`：两平台最终直播补充验证、内容获取接口候选、最终容器回归、预算重启和镜像安全证据。
- `stage-b3-contract-v1/`：ADR-017 的作品采集通道定稿、加密会话复用、抖音拦截契约、
  B站直连分页/文章/图文归一化及离线测试证据；真实 B3 运行仍待执行。
- `cap07-real-run-20261214-1217/`：CAP-07 双平台真实作品、分页、视频、分 P、Opus、
  图文和文章脱敏证据；包含最终字段契约、哈希和限制。
- `bilibili-opus-unified-image-text-v1/`：ADR-024 的 B站 Opus `type=1/0` 统一图文离线
  契约与回归；指定链接的真实复验待新授权。
- `room-auto-binding-v2/`：ADR-025 的仅自动房间绑定离线证据；删除人工输入、B站短号和
  抖音 `room_id` 长期绑定语义，真实 `sec_uid → web_rid` 复验待授权。
- `douyin-browser-live-v1/`：ADR-026 的授权 BrowserContext 直播取流离线证据；B站走
  官方直播 API，抖音只截取页面自身产生的 `web/enter` JSON。
- `session-reuse-v1/`：POC-03 加密登录态复用、按需扫码、CAS 失败回滚和并发单飞的离线证据。
- `bilibili-submission-channels-v1/`：ADR-022 的 B站投稿视频 `arc/search` 与投稿图文
  `opus/feed/space` 双源离线证据；包含 GitHub 参考方案门禁。
- `joint-authorization-2026-12-14/`：Stage B2/B3 共同授权信封的脱敏批准记录。
- `MANIFEST.sha256`：除清单自身外的证据 SHA-256。

本目录不包含真实 Cookie值、二维码、带签名授权 URL或付费 AI 输出。`stage-b/` 和 `stage-b2/` 只保留脱敏后的平台公开元数据、请求统计和用户授权范围内的有界测试结果。
