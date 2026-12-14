# POC-03 证据索引

> 2026-12-14 ADR-015 修订后，`stage-b/request-budget.json`、`stage-b1*` 及
> `stage-b2-reauthorization` 中的请求额度和主机白名单记录均为历史证据。新 Stage B2/B3
> 不再使用预算账本或逐域名白名单；本次修订的离线回归见
> `adr-015-revision-2026-12-14/`。
>
> ADR-033 后平台短链已删除。根目录基线 JSON 及 `cap11-security-v1/v2` 中可能仍出现历史
> `SHORT_LINK` 字段；当前代码和无短链验收以 `cap11-security-v3/` 为准。
>
> `cap01-real-run-20261214-1159/summary.json` 中“真实 403 等待 CAP-11/AT-018”的记录
> 形成于 ADR-032 之前，仅保留为历史限制。ADR-032 已取消真实 403 门槛；当前验收使用
> 真实主动撤销/明确登录失效及离线 403 失败关闭语义。

## 最终验收证据

| 验收 | 最终主证据 |
|---|---|
| CAP-01 | `cap-01-auth-validation.md`、`cap01-real-run-20261214-1159/`、`session-reuse-v1/` |
| CAP-02 | `cap02-uid-status-live-real-run-20261214-1508/`、`cap02-live-monitor-v1/`、`cap02-monitor-bilibili-real-20261214-1621/`、`cap02-monitor-douyin-real-20261214-1650/` |
| CAP-07 | `cap07-real-run-20261214-1217/`、`adr-028-v1/` |
| CAP-11 | `cap-11-security-validation.md`、`cap11-security-v3/`、`cap11-amd64-v1/`、`target-environment-v1/`、`cap11-real-browser-v1/` |
| AT-018 | `at-018-permission-denied-validation.md`、`at018-permission-denied-v1/` |

每项目录均有本地 `MANIFEST.sha256`；根目录清单覆盖根目录文件。最终审计快照与命令见
`closeout-audit-v1/`。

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
  B站直连分页/文章/图文归一化及离线测试证据；真实 B3 结果见后续 CAP-07 与 ADR-028
  证据目录。
- `cap07-real-run-20261214-1217/`：CAP-07 双平台真实作品、分页、视频、分 P、Opus、
  图文和文章脱敏证据；包含最终字段契约、哈希和限制。
- `adr-028-v1/`：ADR-028 动态选择 B站最新新版图文的真实脱敏证据；不绑定固定 Opus ID，
  已确认 `type=0`、`IMAGE_TEXT_OPUS`、作者 UID 和正文/图片。
- `cap11-security-v1/`：ADR-033 前的 CAP-11 历史证据，包含已删除的短链策略、凭证脱敏、
  恶意媒体拒绝和无网络容器回归；不再代表当前验收范围。
- `cap11-security-v2/`：ADR-033 前的短链固定地址传输与 Chromium 代理历史证据；短链
  能力已删除，本目录不再代表当前验收范围。
- `cap11-security-v3/`：ADR-033 后的当前 CAP-11 范围。规范直链保留，B站/抖音短链在
  网络请求前拒绝；Chromium HTTP/HTTPS 固定地址出口通过。双平台真实后台网络和当前
  目标部署网络由 `cap11-real-browser-v1/`、`target-environment-v1/` 验证。
- `cap11-amd64-v1/`：linux/amd64 在 arm64 Docker 主机上的 QEMU 仿真兼容性、容器回归和
  镜像扫描证据；原生 amd64 性能与长期运行仍未验证。
- `target-environment-v1/`：用户确认为目标机器的当前 macOS arm64 Docker Desktop 环境、
  bridge DNS/TLS、非 root 只读容器和 UID/GID 绑定卷写入证据；真实平台和长期稳定性不在
  本证据范围内。
- `cap11-real-browser-v1/`：授权窗口内 B站/抖音真实浏览器后台网络证据；目标身份匹配、
  Stage B3 元数据、固定地址代理统计、媒体请求阻断和临时凭证清理。
- `bilibili-opus-unified-image-text-v1/`：ADR-024 的 B站 Opus `type=1/0` 统一图文离线
  契约与回归；后续真实新版图文验收由 ADR-028 证据补充。
- `room-auto-binding-v2/`：ADR-025 的仅自动房间绑定离线证据；删除人工输入、B站短号和
  抖音 `room_id` 长期绑定语义，真实 `sec_uid → web_rid` 复验待授权。
- `douyin-browser-live-v1/`：ADR-026 的授权 BrowserContext 直播取流离线证据；B站走
  官方直播 API，抖音只截取页面自身产生的 `web/enter` JSON。
- `douyin-uid-status-first-v1/`：ADR-029 的数字主播 UID 状态轮询、开播后
  `room_id → reflow → web_rid`、身份校验和 `web/enter` 离线证据；真实平台待新授权。
- `cap02-uid-status-real-run-20261214-1455/`：ADR-029 首次真实复验。主页数字 UID 和
  授权校验通过，但状态响应未包含目标用户，按 `UNKNOWN` 阻塞；未进入 reflow 或录制。
- `douyin-status-shape-diagnostics-v1/`：ADR-029 状态响应脱敏结构指纹、`TARGET_ABSENT`
  与 `SCHEMA_CHANGED` 分类，以及可选登录/无登录 Cookie 上下文对照的离线证据。
- `cap02-uid-status-compare-real-run-20261214-1543/`：同一授权会话内的已开播/未开播双目标
  真实对照。两个上下文均复现预期差异，未观察到 Schema 或 Cookie 上下文异常。
- `adr-030-v1/`：用户批准 ADR-030 后的 POC 状态映射实现。有效空分组或目标缺失映射
  `OFFLINE`；空 `data`、结构异常和错误保持 `UNKNOWN`，不录制或清空绑定。
- `cap02-uid-status-live-real-run-20261214-1508/`：ADR-029 完整真实链路。数字 UID 状态、
  reflow、`web_rid`、`web/enter` 和 5 分钟 HLS 录制通过；首次 HLS 断流失败单独保留。
- `cap02-live-monitor-v1/`：CAP-02 持续监控状态机与 POC `monitor` CLI 离线证据。
  覆盖 30 秒单飞轮询、`UNKNOWN` 不结束会话、连续 120 秒 `OFFLINE` 才结束、provider
  会话变化不合并、同会话仅一次录制尝试和 P95 统计；真实持续轮询/P95 与持久
  Collector 仍未验证。
- `cap02-monitor-bilibili-real-20261214-1621/`：B站 CAP-02 真实持续检测与录制。
  覆盖 QR/复用登录、自动绑定、OFFLINE→LIVE、UNKNOWN 不结束会话、连续 OFFLINE
  122.493 秒后结束、1 分钟 H.264/AAC 完整解码和 0 小时媒体清理。
- `cap02-monitor-douyin-real-20261214-1650/`：抖音 CAP-02 真实持续检测与录制。
  覆盖数字 UID、`web_rid=null` 离线绑定、多 provider 会话隔离、连续 OFFLINE
  122～123 秒后结束、监控 FAIL 传播和 1 分钟 HLS H.264/AAC 完整解码。
- `session-reuse-v1/`：POC-03 加密登录态复用、按需扫码、CAS 失败回滚和并发单飞的离线证据。
- `at018-permission-denied-v1/`：AT-018 的 403/401 分离、403 不触发扫码、不映射下播和
  旧密文逐字节不变的离线证据；ADR-032 确认业务只处理公开目标，真实 403 不作为门槛。
- `bilibili-submission-channels-v1/`：ADR-022 的 B站投稿视频 `arc/search` 与投稿图文
  `opus/feed/space` 双源离线证据；包含 GitHub 参考方案门禁。
- `joint-authorization-2026-12-14/`：Stage B2/B3 共同授权信封的脱敏批准记录。
- `closeout-audit-v1/`：最终验收/证据一致性审计、复现命令和收口结论。
- `MANIFEST.sha256`：除清单自身外的根目录文件 SHA-256；子目录使用各自清单。

本目录不包含真实 Cookie值、二维码、带签名授权 URL或付费 AI 输出。`stage-b/` 和 `stage-b2/` 只保留脱敏后的平台公开元数据、请求统计和用户授权范围内的有界测试结果。
