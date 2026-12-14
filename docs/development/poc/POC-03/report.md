# POC-03 B站及抖音授权与采集能力验证报告

- 任务：POC-03
- 日期：2026-12-13，首次真实复测与 B站 FLV/HLS、抖音 web/enter 5 分钟录制 2026-12-14
- 阶段A提交：`038bf79`
- 阶段B归档前 HEAD：`1ced117`（并行 M0-01 安全门禁提交；POC-03 不修改 M0/M0-02 代码）
- 收口状态：**PASSED（POC-03 已声明范围）**
- 关联架构：ARCH-10、15～23、28、67、71～73、76、78、80、81、83
- 关联验收：CAP-01、CAP-02、CAP-07、CAP-11、AT-018
- 阶段A：离线 Fake、Adapter 契约、安全状态机、限频、游标、能力矩阵和容器环境
- 阶段B：已完成两平台真实扫码登录、加密状态保存、新容器恢复、目标解析和有限作品探测
- 阶段B1：离线完成持久化预请求预算守卫、并发、重定向、媒体字节、Fail Closed 和容器重启验证
- 阶段B2：历史页面对话路径已完成；2026-12-14 新授权下完成 B站 FLV、B站 HLS、
  抖音 `web/enter` HLS 各 5 分钟真实录制

POC-03 已于 2026-12-14 完成收口审计，当前状态为 **PASSED（已声明范围）**。五项验收
CAP-01、CAP-02、CAP-07、CAP-11、AT-018 均有最终证据映射并通过；双平台真实登录、
加密会话、直播检测与录制、作品采集及采集安全均已完成 POC 验证。CAP-01 以真实平台
主动撤销、旧状态阻断和重新扫码恢复作为本 POC 的过期路径；自然计时到期与正式 CAS
归 M1-01。CAP-11 的 linux/amd64 QEMU、当前目标机器和双平台真实后台网络通过；
ADR-033 明确不支持短链，ADR-032 取消真实 403 验收门槛。原生 amd64 性能、72 小时、
磁盘写满和长期 Spool 背压归 CAP-12/M5。以下增量章节保留当时结论，当前状态以本节、
第 6 节和第 32 节为准。

## 会话复用与按需扫码增量

2026-12-14 新增统一平台会话引导器。Stage B2/B3 数据入口默认先用官方接口校验保存的加密
Storage State；有效时直接复用，不生成二维码；只有状态缺失、平台确认过期或密文无法解密时
才进入一次扫码。扫码成功后才原子替换旧密文，失败保留上一份状态。暂时性网络错误和权限
不足不会误触发登录，同一凭证的检查与扫码由文件锁串行化。

该增量只完成离线验证，未访问真实平台：Ruff、format、mypy 均通过，pytest 为
`128 passed, 5 skipped, 15 subtests passed`。5 个跳过项均为本机 Playwright Chromium
不可用。证据见 `evidence/session-reuse-v1/`。真实自然过期后的扫码恢复、正式产品的凭证
revision/CAS 和 M1-01 Web 登录界面仍未实现或未验证。

## ADR-026 授权 BrowserContext 直播取流增量

抖音直播已从纯 HTTP 主路径改回授权 BrowserContext 页面响应拦截：

```text
长期 web_rid
→ 授权 Chromium 打开直播间
→ 平台页面生成 web/enter 请求
→ 只截取精确路径 2xx JSON
→ status/sec_uid/stream_url/ORIGIN 解析
```

B站直播继续通过授权 BrowserContext 请求官方直播 API。两个平台的直播都复用同一加密
Storage State、目标身份校验和媒体守卫。抖音只监听精确 `web/enter` 路径，不解析 DOM、
不监听推荐流或写操作；页面 context 阻断媒体资源，拿到 JSON 后交给本地 relay/FFmpeg。

本次只完成离线验证，Ruff、format、mypy 通过，完整 pytest 为
`138 passed, 5 skipped, 15 subtests passed`。ADR-026 通道修改后的真实复验尚未执行。
ADR-023 的纯 HTTP/本地签名代码只保留为历史兼容探针。证据见
`evidence/douyin-browser-live-v1/`。

## B站投稿双源增量

ADR-022 已将 B站作品发现从空间动态 feed 拆为两个投稿源：视频使用
`/x/space/wbi/arc/search`，从 nav 获取 WBI 材料后生成 `wts/w_rid`，按 `pn/ps` 分页；
图文使用 `/x/polymer/web-dynamic/v1/opus/feed/space`，按 `has_more` 和上一页最后
`opus_id` 继续。两源分别去重后按投稿时间合并取最近 5 条。所有 B站 Opus 在 Adapter
边界归一为 `IMAGE_TEXT`，详情 `type=1/0` 只作为来源元数据。

当前 POC 代码不再调用 `/x/polymer/web-dynamic/v1/feed/space`。本次只完成离线验证，
Ruff、format、mypy 通过，完整 pytest 为 `130 passed, 5 skipped, 15 subtests passed`；
真实 WBI 风控和双源分页尚未执行。GitHub 方案与离线证据见
`evidence/bilibili-submission-channels-v1/`。

ADR-024 进一步将 B站 Opus `type=1/0` 全部归一为 `IMAGE_TEXT`；旧专栏 ID、`opus_type`
和来源主体类型只作审计。抖音文章继续使用 `ARTICLE`。当前完整回归为
`202 passed, 7 skipped, 17 subtests passed`。ADR-028 又取消了 POC-03 的 `type=1`
验收门槛；真实运行从独立 Opus feed 动态选择最新 `IMAGE_TEXT`，确认了 `type=0`、
`IMAGE_TEXT_OPUS`、作者 UID 和正文/图片。示例 ID `1279068310513647637` 不是固定
验收常量。真实脱敏证据见 `evidence/adr-028-v1/`，统一归一离线证据见
`evidence/bilibili-opus-unified-image-text-v1/`。

## 1. 阶段A授权边界（历史）

阶段A执行时用户尚未提供阶段B所需的：

- 允许测试的平台；
- 账号由用户本人控制并允许主动扫码；
- 允许访问的博主、直播间、作品或时间段；
- 最大请求数、并发、测试时长及媒体下载字节；
- 测试数据保存和删除策略。

阶段A没有访问 B站或抖音网络、没有打开官方登录页、没有读取 Cookie/API Key，也没有调用付费 AI。

阶段B随后由用户明确批准：每个平台 1 位博主、最近 5 条作品、2 条视频、2 条图文、2 篇适用文章、300 次业务请求、直播最多 15 分钟、媒体总量 1 GiB、媒体保留 0 小时、总时长最多 2 小时。完整记录见 `evidence/stage-b/authorization.yaml`。

## 2. 阶段A结果

独立容器在 linux/arm64、UID/GID `10001:10001`、只读根、`network=none`、`cap-drop=ALL`、`no-new-privileges` 条件下运行。测试镜像为 `sha256:5dbda712...ae85cb5`；Playwright 1.66.0 启动 Chromium `160.0.8195.19`，sandbox 保持启用，只加载容器内静态 HTML。

| 检查 | 结果 |
|---|---|
| Ruff / format | PASS |
| mypy strict | PASS |
| pytest | 25 passed、11 subtests passed |
| 两平台 Fake Adapter 契约 | PASS（仅 Fake） |
| 授权状态机、QR过期、Cookie失效映射 | PASS（仅离线） |
| AES-256-GCM Storage State | PASS（仅 Fake state，密文/0600/AAD/无明文） |
| 错误分类/Retry-After/指数退避 | PASS（仅 Fake） |
| 独立平台限频 | PASS（仅 Fake clock） |
| 分页、增量、置顶、失败不推进游标 | PASS（仅 Fake page） |
| 链接 HTTPS/域名/userinfo/端口/IP/短链分类 | PASS（仅离线；短链未解析） |
| Chromium sandbox | PASS |
| 真实平台请求 | NOT_TESTED |

Fake 契约耗时约 B站 `0.35ms`、抖音 `0.13ms`，仅表示本地函数调用，不是平台请求耗时。

## 3. 独立能力矩阵

### B站

| 状态 | 数量 |
|---|---:|
| PASS | 0 |
| PARTIAL_PASS | 2（Storage State 离线实现、CAP-11 离线安全子集） |
| BLOCKED | 12 |
| FAIL | 0 |
| NOT_TESTED | 1（真实请求耗时/平台版本） |

### 抖音

| 状态 | 数量 |
|---|---:|
| PASS | 0 |
| PARTIAL_PASS | 2（Storage State 离线实现、CAP-11 离线安全子集） |
| BLOCKED | 11 |
| FAIL | 0 |
| NOT_TESTED | 2（真实请求耗时/平台版本、文章/分P未知能力；平台字幕已移除） |

真实能力平台版本统一记录为 `UNKNOWN_PENDING_STAGE_B`。完整矩阵见：

- `evidence/bilibili.capability-matrix.json`
- `evidence/bilibili.capability-matrix.md`
- `evidence/douyin.capability-matrix.json`
- `evidence/douyin.capability-matrix.md`

## 4. Adapter 候选接口

两平台分别实现 `PlatformAdapter` 候选：

- `capabilities`
- `check_auth`
- `resolve_creator`
- `get_live_status`
- `resolve_live_media`
- `list_publications`
- `get_publication`
- `resolve_publication_media`

Fake Transport 只返回显式合成 DTO，并记录 operation、参数和本地耗时。媒体 access reference 使用 `secret-ref://` 或内部 SecureStr，不在 `repr` 中显示。平台错误统一为 AUTH_EXPIRED、PERMISSION_DENIED、RATE_LIMITED、NETWORK_ERROR、PLATFORM_UNAVAILABLE、TARGET_ABSENT、CONTENT_DELETED、MEDIA_EXPIRED、UNSUPPORTED_FEATURE、SCHEMA_CHANGED。

`AUTH_EXPIRED` 映射为需要重新扫码，直播状态保持 UNKNOWN；认证/限流/网络错误不会被映射为 OFFLINE。

## 5. 安全与参考资料

- `douyin-monitor` 无 LICENSE 文件，门禁 `blocked`，禁止复制源码和依赖。
- `bili-video` 只参考逻辑，不复制生产依赖、SQLite 持久化或自动关注等写操作。
- `DouyinLiveRecorder` 只参考逻辑，不采用关闭 TLS、硬编码 Cookie 或 shell 字符串。
- 三个参考仓库 commit、license 和阻断项见 `evidence/reference-audit.json`。
- 本任务没有引入任何三个仓库源码或依赖。

### 5.1 内容获取接口候选

用户提供的 ChatGPT 分享页只作为接口线索，不具有官方规范或已确认许可证地位。
真实证据支持以下范围：

- 抖音 `/aweme/v1/web/aweme/post/` 返回 `aweme_list`、`has_more`、`max_cursor`；
  3 页、最近 5 条、置顶和游标均有真实证据。
- 抖音 `/aweme/v1/web/aweme/detail/` 对 2 条真实视频返回 `aweme_detail` 和视频元数据；
  图文和文章详情仍未验证。
- B站 `/x/space/wbi/arc/search` 返回最近 5 个视频 ID；
  `/x/polymer/web-dynamic/v1/feed/space` 的 `major.archive`、`major.draw`、
  `major.opus` 仅为候选映射，当前没有可验收的完整真实详情。
- `aweme_type` 原值可保存，但在取得真实文章响应前不得硬编码类型含义。

完整字段、许可证门禁和未测范围见
`evidence/stage-b2/capture-interface-reference.md`。这些发现只属于 Adapter 候选契约，
不修改正式 OpenAPI、数据库模型或 M1/M2 业务实现。

## 6. 验收状态

| ID | 状态 | 说明 | 最终主证据 |
|---|---|---|---|
| CAP-01 | **PASS（主动撤销与重新授权范围）** | 两平台真实扫码、AES-GCM Storage State、新容器恢复、平台侧 Web 会话撤销、`AUTH_EXPIRED/UNKNOWN` 阻断和重新扫码恢复通过；自然计时到期未单独等待 | `cap-01-auth-validation.md`、`evidence/cap01-real-run-20261214-1159/`、`evidence/session-reuse-v1/` |
| CAP-02 | **PASS（POC 授权正常范围）** | B站完成 OFFLINE→LIVE、1 分钟 H.264/AAC 录制和连续 OFFLINE 122.493 秒后结束会话；抖音 UID 状态→reflow→`web/enter` HLS 5 分钟录制通过；30 秒单飞轮询、UNKNOWN 不结束会话和会话切换已覆盖 | `evidence/cap02-uid-status-live-real-run-20261214-1508/`、`evidence/cap02-live-monitor-v1/`、`evidence/cap02-monitor-bilibili-real-20261214-1621/`、`evidence/cap02-monitor-douyin-real-20261214-1650/` |
| CAP-07 | **PASS（POC-03 内容获取范围）** | B站最近 5 条、2 条视频详情、分 P，以及 ADR-028 动态选择的最新新版图文通过；抖音最近 5 条、5 页/57 条增量、2 条视频详情、1 条图文和 1 篇文章通过 | `evidence/cap07-real-run-20261214-1217/`、`evidence/adr-028-v1/` |
| CAP-11 | **PASS（POC 安全范围）** | 平台会话作用域、规范直链校验、Chromium 受控出口代理、本地 HTTP/HTTPS DNS 重绑定、异常脱敏、恶意媒体拒绝和 sandbox 通过；linux/amd64 QEMU、当前目标机器和双平台真实浏览器后台网络通过 | `cap-11-security-validation.md`、`evidence/cap11-security-v3/`、`evidence/cap11-amd64-v1/`、`evidence/target-environment-v1/`、`evidence/cap11-real-browser-v1/` |
| AT-018 | **PASS（POC-03 公开目标范围）** | 有效状态复用、401/主动撤销、单次扫码、失败保留旧密文及离线 403 失败关闭通过 | `at-018-permission-denied-validation.md`、`evidence/at018-permission-denied-v1/` |

Fake 结果只验证本地接口和错误路径，不替代任何真实平台能力。
正式持久 Collector、M1-01 CAS/API/UI、M1-02 Supervisor 和 M2 产品持久游标不属于
POC-03 完成门槛，其状态分别由对应任务追踪。

## 7. 阶段B执行边界与未完成项

以下为阶段 B 当时的历史边界与后续已收口问题，用于保留证据演进，不表示当前验收仍失败。
用户已确认 [真实授权清单](real-authorization-checklist.md) 中的平台、账号、内容范围和资源限制：

- B站 `7777` 页面返回英雄联盟预约推广页；官方 `getRoomPlayInfo` 复核返回 `live_status=1`，证明不能以推广页推断未直播。媒体 CDN 未获明确授权，预算守卫在下载前拒绝。
- 抖音真实直播返回官方 FLV，H.264 960×540@60fps、AAC 48kHz；受 20 MiB 安全上限截断，完整文件解码和 60 秒 MKV stream copy 未测。
- B站最近 5 条均为视频；用户截图显示投稿页存在“图文 104”，但此次自动探针未解析图文或文章详情。
- 用户截图确认抖音主页存在文章和图文卡片；自动探针最近抓取的 5 条仍均为视频，未完成对应 DTO 解析。
- 没有故意撤销真实 Cookie，也没有访问无权限目标，因此 Cookie 失效及权限不足仍未测。
- 早期探针把全部 XHR 计为业务请求，且两次过期/失败尝试未完整记账。已保存的保守口径在 B站为 777、抖音为 574，超过每平台 300；因此请求预算门禁判为 FAIL，并立即停止后续平台请求。

该统计是当时请求预算实现的失败证据，不能由“分离后的第一方 API 计数较低”抵消。
ADR-015 已于 2026-12-14 修订为平台采集不设请求预算和主机白名单，因此后续复测不再要求
独立请求额度。该历史判断后来已由 CAP-02、CAP-07、CAP-11 和 AT-018 的最终证据补齐。

## 8. 复现与清理

```bash
./scripts/poc03_offline_check.sh /tmp/finintel-poc03-stage-a
./scripts/poc03_code_checks.sh
./scripts/poc03_stage_b_security_gate.sh /tmp/finintel-poc03-stage-b-security
```

输出目录保存容器 summary、两平台矩阵、pytest/Ruff/mypy原始输出、reference audit、浏览器 smoke 和最终镜像漏洞扫描。离线容器通过 `network=none`、只读根和 tmpfs 运行；安全门禁只构建和扫描镜像，不访问平台。没有数据库迁移或生产数据变更，回滚为撤销本任务提交。

## 9. 证据索引

- `evidence/stage-a-summary.json`
- `evidence/container-summary.json`
- `evidence/offline-contract-results.json`
- `evidence/browser-smoke.json`
- `evidence/reference-audit.json`
- `evidence/image-environment.json`
- `evidence/real-authorization-blocker.json`
- `evidence/pytest.txt`、`ruff.txt`、`ruff-format.txt`、`mypy.txt`
- `evidence/host-code-checks.txt`、`contract-regression.txt`、`commands.txt`
- `evidence/security-scan.txt`
- 两平台 JSON/Markdown 能力矩阵
- `real-authorization-checklist.md`
- `stage-b-adr-recommendations.md`
- `evidence/MANIFEST.sha256`
- `evidence/stage-b/authorization.yaml`
- `evidence/stage-b/stage-b-summary.json`
- `evidence/stage-b/request-budget.json`
- `evidence/stage-b/credential-storage-check.json`
- `evidence/stage-b/runtime/`
- `evidence/stage-b/runtime/user-supplied/`
- `evidence/stage-b/matrices/`
- `evidence/stage-b/security/final/`
- `evidence/stage-b/container/`
- `evidence/stage-b2/report.md`
- `evidence/stage-b2/stage-b2-summary.json`
- `evidence/stage-b2/runtime/bilibili-live-api.json`
- `evidence/stage-b2/runtime/`
- `evidence/stage-b2/budget/`
- `evidence/stage-b2/budget-container/`
- `evidence/stage-b2/offline-container/`
- `evidence/stage-b2/container/`
- `evidence/stage-b2/host-code-checks.txt`
- `evidence/stage-b2/security/final-runtime/`
- `evidence/stage-b2/contract-regression.txt`
- `evidence/stage-b2/capture-interface-reference.md`
- `evidence/real-authorization-20261214-1047.md`
- `evidence/real-run-20261214-1047/README.md`
- `evidence/real-run-20261214-1047/summary.json`

## 10. 阶段B实机结果

### 安全门禁

基线测试镜像检出 1 个 Critical：`CVE-2026-144304`，来自 Playwright 基础镜像中未使用的 `virtualenv 21.15.14` 所携带 `certifi 2026.1.4`。修复包括：

- 移除基础镜像中未使用的 `virtualenv`、setuptools、pip 维护工具和 GStreamer bad plugins。
- 将 POC 使用的 `cryptography` 从 `46.0.7` 升级并锁定到 `50.0.2`。
- 对最终 linux/arm64 镜像 `finintel-poc03@sha256:30e7b48d...85cfbf0`
  执行 Docker Scout High/Critical 扫描，结果为 0。
- 最终无网络只读容器回归通过，容器内 pytest 为 `49 passed, 11 subtests passed`；
  Ruff、format 和 mypy strict 均为 0。

真实 Cookie 保存于 AES-256-GCM 密文文件，密钥单独保存，均为 `0600`；证据目录未发现 Cookie 值或带查询参数的签名 URL。扫码成功后二维码截图删除，测试结束后临时密文、密钥和媒体目录删除。

### B站

- 用户主动扫码完成官方登录；官方 nav 返回 `isLogin=true`。
- 新容器解密 Storage State 后会话仍有效，目标空间解析为李大霄 `2137589551`。
- 空间 API 找到最近 5 个视频 ID，并打开 2 个视频页。
- 直接打开直播房间 `32770304`，页面明确显示“房间暂未开播”，HLS 请求数为 0。
- 用户补充确认同一房间当前未开播；官方投稿页截图同时显示“视频 2798”和“图文 104”。
- 空间加载约 `10800 ms`；两条视频页导航约 `9071 ms`、`8781 ms`。
- 由于请求预算失败，停止访问文章、动态、分 P、字幕和短链。

### 抖音

- 首次二维码过期后按用户提示重新生成；第二次由用户主动扫码成功。
- 新容器解密 Storage State 后目标主页仍可访问，解析为李大霄。
- 作品流观察到 3 个响应页，得到最近 5 条作品、3 条置顶旧内容、`has_more` 和游标。
- 最近 5 条均为视频；其中 2 条真实视频详情返回 `aweme_detail` 和视频元数据。
- 用户提供官方主页截图，明确标注文章和图文卡片；另确认直播间 `50141210842` 暂未直播。
- 主页滚动 3 页约 `20908 ms`；两条视频页导航约 `8614 ms`、`7807 ms`。
- 最近作品没有图文、文章、分P或字幕样本；当前直播会话没有形成可监控目标。

### 历史请求预算统计

本阶段未通过请求预算门禁：

| 平台 | 保守全 XHR 已记录数 | 额外未完整记账尝试 | 结论 |
|---|---:|---:|---|
| B站 | 777 | 2 次失败直播页尝试 | FAIL |
| 抖音 | 574（含早期探针） | 1 次过期扫码尝试 | FAIL |

这是初次 ADR-015 下的历史口径。该统计和停止行为继续作为证据保留，但 2026-12-14 修订后
不再是当前请求准入门槛；请求数、分类、主机和字节改为非阻断遥测。

## 11. 阶段B1离线收敛

Stage B1 已实现独立 Request Budget Guard 候选，并通过本地 HTTP、合成 Playwright 和真实容器重启验证。详细实现、正式 ADR-015、历史提案、故障注入矩阵和新的 B2/B3 授权清单见：

- `stage-b1-report.md`
- `../../../adr/ADR-015.md`
- `adr-015-proposal.md`（历史提案）
- `evidence/stage-b1/`
- `stage-b2-b3-plan.md`
- `real-authorization-checklist-stage-b2-b3.md`

Stage B1 不访问真实平台，也不改变历史 `777/300`、`574/300` 的 FAIL 结论。真实复测必须等待新的显式授权。

## 12. 阶段B2最终直播结果

本节记录初次 ADR-015 下的历史执行。媒体主机白名单和字节上限现已撤销，历史
`BLOCKED`、20 MiB 截断结论只描述当时策略，不代表修订后的再次验证结论。

### B站

`https://live.bilibili.com/7777` 页面返回“英雄联盟：曙光预约启动”推广页，但官方
`/xlive/web-room/v2/index/getRoomPlayInfo` 接口复核结果与之不同：

- `code=0`、`live_status=1`、`room_id=545068`、`uid=8739477`
- HTTP-FLV AVC：H.264 + AAC，1280×720，接口同时列出 1080P、2K、4K 清晰度
- HTTP-HLS TS/fMP4：AVC/HEVC 描述均返回
- 接口耗时约 `1121 ms`
- 直播状态监听：`PARTIAL_PASS`（单次及单目标链路通过；监控状态机离线通过，
  真实持续轮询和 P95 未测）
- 授权直播媒体：`BLOCKED`（媒体 CDN 域名未获当前预算策略批准，下载 0 bytes）
- 没有启动录制

首次媒体请求使用 API 返回的 `d1--cn-gotcha04.bilivideo.com`，被官方
CDN 重定向到 `18803b4d1109f2c02fdf2e62a7e4cc5d.v.smtcdns.net` 后由预算守卫拒绝；
第二次接口返回 `d1--cn-gotcha09.bilivideo.com`，同样不在批准主机列表。两次均未
跟随未授权重定向，也未读取媒体字节。完整签名 URL 未写入证据。

### B站 POC 与正式取流守卫对齐

2026-12-14 POC 代码已按 ADR-025 和 `live-room-binding-v2.md` 收敛：

- 不再接受人工房间号或直播 URL；B站只从账号资料和官方房间 API 自动取得标准 `room_id`。
- 不再读取、保存或测试 B站 `short_id`、短号别名和 `MANUAL` 模式。
- 无论房间号来自空间资料缓存还是自动重解析，都无条件校验 `data.uid` 与目标空间 UID 一致。
- `live_status=1` 才允许继续；隐藏、锁定或未通过房间密码校验的加密房间不得解析媒体。
- 媒体候选仅接受非 DRM AVC，优先 HTTP-FLV，其次 HTTP-HLS TS/fMP4。
- POC CLI 增加 `--media-preference auto|flv|hls`；容器入口对应
  `POC03_BILIBILI_MEDIA`，可强制验证 HLS 路径。
- 同一媒体族保存多个 CDN 候选，主地址连接失败时按顺序切换；证据只记录候选序号和数量，
  不保存含签名的完整 URL。
- HLS 清单、子清单和媒体分片由 Collector 本地 loopback 中继重写和转发，FFmpeg 不直接
  访问远端 CDN；`EXT-X-MAP`、加密 key、Range、跨域 Cookie 隔离和直播清单刷新均有测试。

离线验证使用 pytest、Ruff、format 和 mypy strict。完整 POC 测试结果为
`110 passed, 5 skipped, 15 subtests passed`；跳过项仅为当前宿主机 Playwright Chromium
不可用。新增覆盖包括标准号自动解析、UID 不匹配、未开播、隐藏/锁定/加密阻断、
`auto/flv/hls` 选择、CDN 候选切换、HLS 回退、嵌套清单、初始化片、密钥、Range、
直播清单刷新、跨域资源不继承 Cookie，以及真实 FFmpeg 将 fMP4 HLS 经 loopback 中继
录制为 MKV。Stage B3 另覆盖加密会话复用、抖音作品路径拦截契约和 B站直连动态分页/
文章/图文归一化。测试同时保留参考仓库的固定 commit、许可证和复用门禁。

该结果只证明代码与 fixture 门禁对齐。真实 B 站 HLS 回退、产品纯自动房间绑定、
API/DB 持久化及 AT-039～044 仍由 M1-01/M1-02 实现和验收，不能据此宣称已通过。共同授权
窗口已于 `2026-12-14T06:24:08+08:00` 到期，本轮没有再次访问真实 B 站。

### 抖音

`https://live.douyin.com/352031498645` 产生官方 FLV 请求，最终媒体主机为 `pull-flv-f26.douyinliving.com`。受控媒体下载器捕获到 20 MiB 后自动停止：

| 项目 | 实测 |
|---|---|
| 协议 | FLV |
| 视频 | H.264，960×540，60 fps |
| 音频 | AAC，48 kHz，双声道 |
| 视频 PTS | 2800.641s → 2949.508s，跨度 148.867s |
| 文件大小 | 20,971,520 bytes |
| SHA-256 | `a09ff1ab1eb618d5224ca983842b6bc7311e8b877f86d5ee7fa5b2e08e79c79f` |
| 前 10 秒解码 | PASS，ffmpeg 退出码 0 |
| 全文件解码 | NOT ASSERTED，20 MiB 边界截断在流中间 |
| 60 秒 MKV + 6 秒 TS Spool | NOT TESTED |

流选择语义参考 `ihmily/DouyinLiveRecorder` 的 MIT commit `add187f8…/src/stream.py`，仅参考逻辑，不复制源码或依赖。真实 CDN、编码和单流获取为 PASS 子集；不得外推为完整 ADR-013 录制通过。

2026-12-14 用户进一步批准正式 Adapter 通过
`live.douyin.com/webcast/room/web/enter/` 直接解析 `web_rid`、`stream_url` 和 ORIGIN
FLV/HLS 候选；ADR-026 将该请求恢复为由授权平台页面生成并拦截 JSON。实施契约见
ADR-025、ADR-026 与 `docs/architecture/live-room-binding-v2.md`。

### 抖音解析与历史兼容探针

- `douyin_web.py` 保留统一 `DouyinWebStreamData` DTO、响应解析、媒体候选选择和历史
  纯 HTTP/本地签名探针；当前直播 Adapter 不用纯 HTTP 主路径。
- 响应必须包含有效 `data.data[0]`、`data.user`、`status`、主播 `sec_uid` 和
  `stream_url`；身份不匹配、空数据、风控/非 JSON、缺流和无可播放候选均显式失败。
- `pull_datas` 与 `live_core_sdk_data` 均覆盖；ORIGIN HLS/FLV 追加 `codec` 后与平台
  质量映射合并，平台同名键优先。
- 固定 Cookie 和吞异常返回空主播对象已删除；浏览器请求不记录 Cookie、完整 query、
  `a_bogus` 或签名媒体 URL。
- `bind` 模式可在不录制的情况下验证并输出 B站/抖音房间绑定；`discover`/`record`
  继续完成 LIVE 状态校验、媒体解析和录制。

离线证据见
`docs/development/poc/POC-03/evidence/live-room-binding-v1/README.md`。该离线结论在
2026-12-14 新授权前形成；随后真实 `web/enter`、HLS 和媒体录制结果见第 15 节。

## 13. Stage B1 架构收敛与后续复测准备

ADR-015 于 2026-12-14 按用户决策修订并保持 accepted：

- POC-03 和正式平台的采集路径不设总请求、分类请求、重试、重定向或媒体字节准入预算；
  防死循环的有界重定向、有限尝试和 deadline 继续保留。
- 不维护页面、API 或媒体 CDN 主机白名单，合法媒体 URL 由已授权平台 adapter 取得。
- 历史 SQLite 预算守卫、离线门禁和 `777/300`、`574/300` 统计保留为历史证据，不再作为
  当前平台采集运行门槛。
- AI/金融付费调用继续执行 ARCH-38、ARCH-49、ARCH-54 的费用预算和工具权限交集。

安全门禁继续覆盖 TLS、URL userinfo、公共地址、DNS rebinding、有界重定向、跨主机凭证
隔离、浏览器后台网络、Service Worker/Worker/WebRTC/WebTransport/WebSocket、超时、
并发媒体、录制时长、人工取消和 FFmpeg loopback 中继。请求遥测不再转化为隐藏额度。

Stage B2 和 B3 共用一份新的平台、内容和时间授权信封，旧授权不得延续：

- `real-authorization-checklist-stage-b2-b3.md`：共同信封。
- `stage-b2-authorization-checklist.md`、`stage-b3-authorization-checklist.md`：仅保留字段参考，
  不再是独立授权入口。

ADR-015 本身不构成真实平台访问授权。用户随后以共同授权信封
`poc03-common-20261214-01` 批准 Stage B2/B3，有效期为
`2026-12-14T02:24:08+08:00` 至 `2026-12-14T06:24:08+08:00`；真实复测结果出来前
POC-03 继续保持 `IN_PROGRESS`。

历史 Stage B2 无网络容器回归保留为 `49 passed, 11 subtests passed`。本轮补充门禁
使用 linux/arm64 镜像 `sha256:7105206a…`，容器 pytest 为
`58 passed, 15 subtests passed`，High/Critical 为 0。跨容器预算门禁在 299 次预占后
只允许最后 1 次请求，15 次并发请求被拒绝，本地服务总命中数为 300。

## 14. 作品采集通道定稿

2026-12-14 用户确认 POC 与正式设计采用同一作品采集通道，初始版本见 ADR-017；
B站投稿发现随后由 ADR-022 修订：

- 抖音作品由加密会话恢复后的 Chromium 打开授权主页，由页面自身触发首方作品请求。
  Adapter 只截取 `/aweme/v1/web/aweme/post/`、`/aweme/v1/web/aweme/detail/` 和
  `/aweme/v1/web/user/profile/other/` 的 JSON；不解析推荐卡或作品 DOM。
- B站投稿视频直接通过加密会话请求 `/x/space/wbi/arc/search`，使用 nav 提供的 WBI 材料
  生成 `wts/w_rid`，按 `pn/ps` 分页；投稿图文使用
  `/x/polymer/web-dynamic/v1/opus/feed/space`，通过 `has_more` 和前页最后 `opus_id`
  继续分页。视频 view、OPUS detail 和分 P 等主链路均以 API 响应为准，不依赖页面 DOM
  或推广页状态。`/x/polymer/web-dynamic/v1/feed/space` 不再用于作品发现。
- 平台字幕探测已按 ADR-019 移除。
- 两种通道复用同一目标身份、分页游标、平台 ID 幂等和统一错误语义。正式业务层只能通过
  PlatformAdapter 访问，不得直接请求平台 URL 或读取 Cookie。

Stage B3 离线执行器已接入加密 Storage State，并在输出中记录固定通道、截取路径、分页和
身份证据。本节定稿当时没有真实 Stage B3 运行结果；2026-12-14 后续真实结果见第 15 节。
离线通过仍不得替代真实平台的图文、文章、分 P 和授权失效验证；平台字幕不属于当前能力。

## 15. 2026-12-14 新授权真实复测

用户以 `poc03-user-20261214-1047` 授权 `2026-12-14 10:47～12:47` 对指定 B站/抖音目标执行
只读验证。完整脱敏摘要见 `evidence/real-run-20261214-1047/summary.json`。

### 登录与房间

- B站历史真实扫码成功，AES-GCM Storage State 保存；目标 UID `8739477` 与房间 UID
  一致，标准房间号 `545068`，状态 `LIVE`。当时的短号输入证据仅保留为历史，ADR-025 后
  已移除短号逻辑。
- 抖音真实扫码成功；目标 `sec_uid` 与直播间主播 `sec_uid` 一致，`web_rid=50141210842`，
  内部房间 ID `7718955475999623962`，`status=2`。
- 历史真实验证采用隔离 Chromium 内官方直播页生成的 `web/enter` 请求并捕获 2xx JSON。
  ADR-026 恢复该通道后仍需用最新代码重新授权复验，确认身份校验、媒体候选和 FFmpeg
  链路。

### 5 分钟录制

| 路径 | 状态 | 视频分片 | Spool | PCM16 音频 | 结果 |
|---|---|---:|---:|---:|---|
| B站 FLV | PASS | 6（5×60s+尾片） | 51 | 11 | 0 丢帧，全部解码通过 |
| B站 HLS | PASS | 6（5×60s+尾片） | 51 | 11 | 91 次清单、103 个资源，全部经 loopback 中继 |
| 抖音 `web/enter` HLS | PASS | 6（5×60s+尾片） | 52 | 11 | 70 次清单、77 个分片，全部经 loopback 中继 |

抖音 FLV 两次在 CDN 重定向后连接超时且传输 0 bytes，按候选规则切换到 HLS 后通过；
该失败保留为真实限制证据。

### 作品与安全

- B站状态 `PASS（分类变更待复验）`：最近 5 条、重复扫描一致、2 条视频详情/分 P，
  `type=1/0` 共 3 条 Opus 统一归一为图文；详情使用统一 `opus/detail` API。
- 抖音状态 `PASS`：5 页/57 条增量、最近 5 条、2 条视频详情、1 条图文和 1 篇文章通过；
  图文在无 `aweme/detail` 时使用精确 ID 的首方 SSR JSON。
- linux/arm64 最终镜像安全扫描 751 个包，Critical/High 为 0；证据见
  `evidence/cap07-real-run-20261214-1217/security/`。
- 自然计时到期未单独等待；ADR-032 取消真实 403 门槛，403 映射由离线测试保证。
- CAP-01 后续复测已完成用户主动撤销与重新授权：两平台旧 Web 会话均返回
  `AUTH_EXPIRED`，`bind` 保持 `UNKNOWN`，重新扫码后恢复 `VALID`。脱敏证据见
  `evidence/cap01-real-run-20261214-1159/`；ADR-032 不再要求单独构造真实 403。

## 16. 2026-12-14 CAP-02 直播取流与录制复测

用户以 `cap02-user-20261214-1358` 授权 `2026-12-14 13:58～15:58` 对指定 B站和抖音
主页执行只读直播身份校验、取流与录制。脱敏证据见
`evidence/cap02-real-run-20261214-1358/`。

| 路径 | 状态 | 录制时长 | 视频分片 | Spool | PCM16 音频 |
|---|---|---:|---:|---:|---:|
| B站 FLV | PASS | 301.72s | 6（5×60s+0.678s） | 51 | 11 |
| B站 HLS | PASS | 303.99s | 6（5×60s+9.131s） | 52 | 11 |
| 抖音 `web/enter` HLS | NOT_LIVE / UNKNOWN | 0s | 0 | 0 | 0 |

- B站自动绑定标准房间号 `545068`，目标 UID `8739477` 与房间 UID 一致。
- FLV 和 HLS 均完成单上游 loopback 中继、60 秒关键帧边界分段、全分片解码和
  16 kHz 单声道 PCM16 音频提取；两条路径均未记录远端媒体 URL。
- HLS 共经过 91 次清单请求和 104 个资源请求，全部为本地 loopback 连接。
- 抖音扫码后目标主页未暴露正在直播的房间，执行器返回 `NO_ROOM`，
  `binding_state=UNRESOLVED`、`provider_state=UNKNOWN`；未开始录制，也未伪造成功。
- 临时二维码、AES-GCM Storage State 和密钥已删除；媒体保留 24 小时。

## 18. 2026-12-14 抖音 web_rid-first 实机尝试

用户以 `cap02-web-rid-first-user-20261214-1437` 授权对指定抖音主页执行 ADR-027 的两阶段
验证。代码提交为 `089d610`，镜像为
`finintel-poc03@sha256:d7f11daa14aa31c595eb3908a8fe24a587c74dc2e270047351e780a009393a89`。

- 第一次二维码过期；第二次扫码成功。
- 目标主页首方用户资料没有返回合法数字 `web_rid`，也没有可用的当前直播入口。
- 按 ADR-027 在阶段一停止，结果为 `UNRESOLVED`、`provider_state=UNKNOWN`。
- 没有获得 `web_rid`，因此未执行基于 `web_rid` 的开播状态查询，也未启动 HLS 录制。
- 未使用主播名、单次 `provider_room_id` 或猜测地址代替长期绑定值。
- 二维码、AES-GCM Storage State 和密钥已删除；没有生成媒体文件。

该结果只证明本次响应没有提供可用于长期绑定的 `web_rid`，不能外推为账号没有直播间，
也不能记为 `OFFLINE`。证据见 `evidence/cap02-web-rid-first-real-run-20261214-1437/`。

## 17. 2026-12-14 抖音单目标 CAP-02 录制复测

用户以 `cap02-douyin-user-20261214-1417` 授权 `2026-12-14 14:17～16:17` 对指定抖音主页
执行只读直播身份校验和 `web/enter` HLS 录制。脱敏证据见
`evidence/cap02-douyin-real-run-20261214-1417/`。

- 自动解析长期 `web_rid=434577089759`，目标 `sec_uid` 与主播 `sec_uid` 一致。
- 授权 Chromium 页面自身生成 `/webcast/room/web/enter/` 请求，Adapter 只截取该精确路径
  的 2xx JSON；单场 `provider_room_id=7719020248250288950`，状态为 LIVE。
- HLS 录制时长 `302.42s`，包含 5 个完整 60 秒分片和一个 `2.029s` 尾片；51 个 Spool、
  11 个 PCM16 音频任务，全部关键帧、流复制边界、全解码和音频校验通过。
- 136 次清单请求和 154 个 HLS 资源请求全部经单上游 loopback 中继，未记录远端媒体 URL。
- 源文件 604,413,157 bytes，SHA-256 为
  `83a1dcee7ec6da5c17c93c10208053f0ec742716b060a5d9a94a27712a131999`。
- 临时二维码、AES-GCM Storage State 和密钥已删除；媒体保留 24 小时。

## 19. 2026-12-14 抖音 UID 状态优先收敛

ADR-027 的实机尝试证明：未开播主页可能不返回长期 `web_rid`，因此不能把取得
`web_rid` 作为开始直播轮询的前置条件。用户随后确认 POC 与正式产品统一改为
ADR-029：

```text
sec_uid + 数字 platform_user_id
→ check_user_live_status(platform_user_id)
→ LIVE 时取得当次 provider_room_id
→ room reflow
→ 校验 room_id + owner.sec_uid
→ 保存/确认 web_rid
→ web/enter
→ 校验 provider_room_id + owner.sec_uid + LIVE + 媒体
→ 录制
```

- 未开播允许 `web_rid=null`，账号仍可保存并轮询。
- 状态或 reflow 失败保留已有 `web_rid`；只有当次房间身份匹配时才更新长期绑定。
- `provider_room_id` 只进入当前 LiveSession，不能写回长期 `web_rid`。
- `web/enter` 的 provider room 与状态/reflow 不一致时禁止录制。
- 离线新增 UID 状态、reflow 和状态失败保留绑定测试；完整回归为
  `149 passed, 5 skipped, 15 subtests passed`，Ruff、format、mypy strict 和最终设计
  静态校验通过。
- 本轮未访问真实平台；真实 UID 状态、reflow 和 `web/enter` 连续复验仍需新的明确授权。

证据见 `evidence/douyin-uid-status-first-v1/`。GitHub 行为参考
`Johnserf-Seed/f2@f6be8c0ffba9a127075bbeafe4838716650b6325`（Apache-2.0），不复制源码
或签名实现。

## 20. 2026-12-14 ADR-029 真实状态复验

用户以 `cap02-uid-status-user-20261214-1455` 授权指定抖音主页执行 UID 状态优先复验。
镜像为 `finintel-poc03@sha256:eaf08955219f235198fb740a36c9a3498a74ff6851e6064a726df018302aae19`，
linux/arm64 镜像 751 个包，Critical/High/Medium/Low 均为 0。

- 前两张二维码过期，第三张扫码成功；授权状态和主页身份校验通过。
- 从主页首方资料取得数字主播 UID `1842377753107949`。
- 按数字 UID 请求首方直播状态成功返回 JSON，但响应中没有目标用户记录。
- 按 ADR-029 严格映射为 `SCHEMA_CHANGED`、`provider_state=UNKNOWN`。
- 没有进入 room reflow，没有取得/更新 `web_rid`，没有执行 `web/enter` 或 HLS 录制。
- 本次没有足够证据判为 OFFLINE；未伪造录制成功。二维码、登录态、密钥和临时目录已删除。

该结果验证了主页数字 UID 提取和授权状态，但未验证“开播”分支。后续需先用脱敏响应结构
确认空用户记录是否明确表示未开播，再在新授权窗口验证 reflow、`web_rid` 和 HLS。
证据见 `evidence/cap02-uid-status-real-run-20261214-1455/`。

## 21. 2026-12-14 ADR-029 完整真实录制

用户以 `cap02-uid-status-live-user-20261214-1508` 授权第二个抖音目标。镜像为
`finintel-poc03@sha256:797f386b9e93de2ae2698732246ca75e6a52fecd37fcd6d72b6a15dbf0808030`，
linux/arm64 镜像 751 个包，Critical/High/Medium/Low 均为 0。

- 主页数字主播 UID `74907973890`，UID 状态接口返回 LIVE。
- 当次 `provider_room_id=7719020248250288950`。
- reflow 返回相同 room ID、目标 `sec_uid` 和长期 `web_rid=434577089759`。
- `web/enter` 的 provider room、主播身份和媒体响应校验通过。
- HLS 录制 `302.998s`，6 个视频分片（5×60s + 4.015s 尾片），51 个 Spool、
  11 个 PCM16 音频任务；135 次清单、154 个资源请求全部经单上游 loopback 中继。
- 第一次尝试在约 `284.48s` 因 HLS 分片缺失、时间戳损坏和 CDN 连接超时失败；顺序重试
  后完整 PASS。失败证据单独保留，未覆盖或改写。
- 二维码、登录态和密钥已删除；两次尝试媒体经用户复核后立即删除。

证据见 `evidence/cap02-uid-status-live-real-run-20261214-1508/`。

## 22. 2026-12-14 CAP-11 采集安全离线收口

本轮没有访问真实平台，只处理当前授权窗口结束后可安全完成的安全门禁。

- Storage State 在平台校验、加密保存和 BrowserContext 恢复前，只保留当前平台自身的
  Cookie 域与 HTTPS origin；第三方 Cookie/localStorage 被裁剪。
- 短链解析增加逐跳策略：最多 5 跳，每跳重新校验平台域名、HTTPS、端口、路径与公共地址；
  跨平台、私网、缺 Location 和循环重定向失败关闭，回调不携带凭证。
- 通用异常证据中的 URL、查询串及 Cookie/Authorization/SID/Token 字段统一脱敏。
- 媒体中继校验并规范化远端 Content-Type，阻止本地响应头注入；HLS 中间文件只用随机
  令牌、哈希和白名单后缀；恶意媒体必须无法通过 ffprobe 与完整解码。
- 宿主回归为 `163 passed, 5 skipped, 15 subtests passed`；无网络、只读根、非 root
  容器为 `168 passed, 15 subtests passed`。
- 当前 linux/arm64 镜像 `sha256:8fcebf4f794fcaf29a5a80b630eec5a3610440615be29619530e0ea30270d30d`
  经 Docker Scout 扫描 751 个包，High/Critical 为 0。

CAP-11 当时仍为 `PARTIAL_PASS`。后续固定地址与 Chromium 代理增量见第 25 节；真实短链、
linux/amd64 和部署网络仍需验证。详细验收与命令见 `cap-11-security-validation.md`。

## 23. 2026-12-14 抖音状态响应诊断离线收口

首次 ADR-029 真实复验只证明响应未包含目标用户，不能据此判断 `OFFLINE` 或真实 Schema
变化。离线新增 `DouyinUserLiveStatusShape`，只记录顶层字段名、`status_code`、`data`
类型/分组数量、`user_live` 条目数量、目标 UID 是否出现及关键字段是否存在；不保留原始
响应、其他用户 ID、昵称、Room ID 值、Cookie 或签名。

- 结构有效但无目标记录映射为 `TARGET_ABSENT`，`provider_state` 仍为 `UNKNOWN`。
- `status_code`、`data` 或分组结构异常映射为 `SCHEMA_CHANGED`；平台非零业务码仍映射
  `PLATFORM_UNAVAILABLE`。
- `POC03_DOUYIN_STATUS_COOKIE_COMPARE=1` 可在下一次显式运行时，对状态和 reflow 各做
  一次不带登录 Storage State 的 BrowserContext 对照请求，并记录脱敏结构差异。
- Cookie 对照失败不会绕过主请求或录制安全门禁；`TARGET_ABSENT` 不会自动改为 `OFFLINE`。
- 宿主完整离线回归为 `170 passed, 5 skipped, 15 subtests passed`；Ruff、format 和
  mypy strict 通过。

本增量没有访问真实平台。证据见 `evidence/douyin-status-shape-diagnostics-v1/`。下一次
真实复验仍需新授权窗口，并应同时提供已开播与明确未开播目标。

## 24. 2026-12-14 抖音 UID 状态双目标真实对照

用户以 `cap02-uid-status-compare-user-20261214-1543` 指定同一窗口内的已开播与明确未开播
目标。本轮只执行身份、UID 状态和 reflow，未执行 `web/enter` 或 HLS 录制。

- 已开播目标数字 UID `74907973890`，状态 LIVE；room ID
  `7719020248250288950` 经 reflow 匹配目标 `sec_uid` 并解析
  `web_rid=434577089759`。
- 明确未开播目标数字 UID `1842377753107949`，身份校验通过；状态响应的顶层
  `status_code=0`、`data` 为数组、1 个有效分组、`user_live` 为 0 条。
- 两个目标在登录态与无登录 Storage State 下结果一致：已开播均出现目标记录，明确未开播
  均无目标记录。
- 未观察到 Schema 变化，也未复现登录 Cookie 导致空结果的问题。
- 未开播目标仍按现行 ADR-029 映射 `TARGET_ABSENT/UNKNOWN`，没有自行改为 `OFFLINE`。
- 镜像 linux/arm64，751 个包；Critical/High 为 0，Medium 240、Low 17。不能声称
  所有严重级别均为 0。
- 二维码、加密登录态、密钥和临时运行目录已删除；没有媒体文件。

证据见 `evidence/cap02-uid-status-compare-real-run-20261214-1543/`。基于该证据提出并经
用户批准 ADR-030，将结构完整的无目标记录映射为 `OFFLINE`。

## 25. 2026-12-14 ADR-030 状态映射实现

- `DouyinUserLiveStatus.record_present` 区分明确状态记录与目标缺失推导。
- `status_code=0`、至少一个有效 `user_live` 分组、全部分组/条目结构有效且目标 UID
  缺失时返回 `status=0`、`record_present=false`，`provider_state=OFFLINE`。
- 空 `data` 仍返回 `TARGET_ABSENT`，保持 `UNKNOWN`；部分/全部结构损坏返回
  `SCHEMA_CHANGED`；网络、鉴权、风控和非零业务码继续为 `UNKNOWN`。
- `bind` 在目标缺失时返回 `OFFLINE`，已有 `web_rid` 保留、绑定保持不变。
- `discover` 的 `NOT_LIVE` 失败证据记录 `provider_state=OFFLINE`；不执行 reflow、
  `web/enter` 或 FFmpeg。
- 完整宿主回归为 `179 passed, 6 skipped, 15 subtests passed`；Ruff、format、mypy strict
  和最终设计静态检查通过。

证据见 `evidence/adr-030-v1/`。这属于 POC 状态机实现；正式 M1-01/M1-02 的 API、
数据库与 UI 状态机仍待实施。

## 26. 2026-12-14 CAP-11 DNS 固定与 Chromium 受控出口

本轮没有访问真实平台，补齐 CAP-11 中可由本地故障注入验证的连接安全缺口。

- 短链默认传输先解析全部 A/AAAA，任一地址非公共即失败关闭；实际 HTTPS 连接只使用一个
  已验证地址，TLS 仍校验证书主机名，且不自动跟随重定向或携带 Cookie。
- Chromium 统一通过仅监听 `127.0.0.1` 的受控出口代理，禁用 QUIC 和 loopback bypass；
  代理在建立上游连接前执行相同的公共地址校验和固定地址连接。
- 本地故障注入中，解析器第一次返回测试地址，后续若再次解析则直接失败；容器内 Chromium
  页面仍可加载，证明浏览器未绕过代理或二次解析。
- Host 回归为 `201 passed, 7 skipped, 15 subtests passed`；无网络、只读根、非 root
  容器实际执行 Chromium HTTP 与 HTTPS CONNECT 测试，共 `208 passed, 15 subtests passed`。
- 最终 linux/arm64 镜像
  `sha256:9972443d8698a5d7ae38b78c3aca2e069c6bea624f261d89bbfd09f018ff9e79`
  扫描 751 个包，High/Critical 为 0。
- ADR-032 进一步取消真实 403 验收门槛；公开目标业务不构造独立身份和受限目标，
  403 失败语义继续由离线契约与故障注入测试保证。

CAP-11 当时保持 `PARTIAL_PASS`。ADR-033 后续删除短链，因此本节中真实短链待验证项已失效；
当前范围见第 29 节与 `evidence/cap11-security-v3/`。

## 27. 2026-12-14 CAP-02 直播监控状态机离线收口

新增 `live_monitor.py` 与 Stage B2 `monitor` 入口，把平台直播观察与录制会话生命周期分离：

- `--mode monitor` 启动时只解析一次目标身份；之后轮询状态，发现 LIVE 后调用现有授权
  取流与录制链路，并写入 `{platform}-live-monitor.json`。
- 同一 `provider_session_id` 只允许一次录制尝试，失败也不自动重复启动 FFmpeg；
  会话 ID 改变后允许新录制。
- 默认 30 秒轮询；同一账号最多一个在途状态请求。
- 首次 `LIVE` 建立会话；`provider_session_id` 改变时产生新会话，不把新旧两场合并。
- 短暂 `OFFLINE` 只进入 `INTERRUPTED`；必须连续取得 120 秒明确 `OFFLINE` 才结束会话。
- `UNKNOWN`、鉴权、网络、限流和风控错误均不映射为下播，并中断连续下播确认计数。
- 重试间隔不小于常规轮询间隔，并受 `Retry-After` 和最大间隔约束。
- 抖音 UID 状态优先链路允许 LIVE 快照先有 `provider_session_id`、尚无 `web_rid`；
  OFFLINE/UNKNOWN 快照允许 `web_rid=null`。
- 最近秩 P95 请求延迟统计已实现；本地 Fake 样本不能替代真实平台检测 P95。

完整宿主回归为 `202 passed, 7 skipped, 17 subtests passed`。跳过项均为宿主缺少
Playwright Chromium 的既有测试。本轮没有访问真实平台，没有新增授权、数据库迁移、
API 或 UI。证据见 `evidence/cap02-live-monitor-v1/`。

CAP-02 仍为 `PARTIAL_PASS`：单目标真实取流与录制已通过，监控状态机离线语义已通过；
真实 OFFLINE→LIVE 持续轮询、P95≤60 秒、真实会话切换和下播确认仍待授权窗口与
M1-02 持久 Collector 完成。POC `monitor` 在录制期间会同步阻塞同循环状态查询；
正式产品必须由 M1-02 独立 Supervisor 隔离录制与监控。

## 28. 2026-12-14 AT-018 权限拒绝离线收口

本轮没有访问真实平台，补齐 AT-018 中可在本地安全验证的权限失败隔离。

- HTTP 403 映射 `PERMISSION_DENIED` 和 `PERMISSION_REVIEW`，不请求重新扫码，也不映射
  `OFFLINE`。
- 已保存加密会话在验证时遇到 403，不调用二维码授权回调；原密文逐字节不变且仍可解密。
- HTTP 401 继续映射 `REQUIRE_RESCAN`；既有单飞扫码、扫码失败保留旧状态和新状态复验失败
  回滚测试继续通过。
- 目标测试 `2 passed`，相关测试文件 `16 passed`；Ruff、format 和 mypy strict 通过。
- 初次全量回归暴露的直播轮询重试间隔测试已由 CAP-02 增量修正；最终完整宿主回归为
  `202 passed, 7 skipped, 17 subtests passed`，该修正不改变 AT-018 的权限失败语义。

ADR-032 确认业务只处理公开可访问目标，真实 403 不再是验收门槛。POC-03 在公开目标范围
将 AT-018 记为 `PASS`；正式 M1-01 的数据库 CAS、AuthSession API、Collector 专用角色
和 UI 仍未实现。POC-03 仍因 CAP-11 浏览器后台网络和长期运行等门槛保持
`IN_PROGRESS`。证据见 `at-018-permission-denied-validation.md` 与
`evidence/at018-permission-denied-v1/`。

## 29. 2026-12-14 ADR-033 删除短链支持

用户明确决定不支持平台分享短链。实现和验收范围已收窄为规范直链：

- 删除 `SHORT_LINK` 类型、`b23.tv`/`v.douyin.com` 域名、逐跳重定向解析器、专用 CLI
  和真实短链授权要求。
- B站/抖音短链在 DNS、HTTP、浏览器导航或媒体请求前明确失败；不保留隐藏开关。
- 规范视频、图文、文章、直播间和用户主页直链继续支持。
- Chromium 受控出口代理继续保留，服务规范直链、登录、采集和 API 后续连接。
- Host 回归为 `199 passed, 7 skipped, 17 subtests passed`；无网络只读容器为
  `206 passed, 17 subtests passed`，HTTP 与 HTTPS CONNECT 固定地址测试均实际执行。
- 最终 linux/arm64 镜像 `sha256:db0e7846de7315edf4ca6cfb50ae185a642c3df9edc4a6679dcd3cb7ce11b1da`
  扫描 751 个包，High/Critical 为 0。
- linux/amd64 在 arm64 Docker 主机上通过 QEMU 仿真：`206 passed, 17 subtests passed`，
  镜像 `sha256:a1029294cb1a5f19b8709e6c99e6d588449b1bf72f7b07f90adb7af1d87e7d8c`，
  756 个包，High/Critical 为 0；功能兼容 PASS，原生性能和长期运行未测。
- 当前 macOS arm64 机器已确认为目标部署机器；Docker bridge 公网 DNS/TLS 1.3、非 root
  只读容器和 UID/GID 10001 绑定卷写入通过。
- 用户授权的 B站和抖音公开目标已完成真实浏览器后台网络验证：本人扫码、目标身份匹配、
  作品元数据成功；B站代理 1 次解析/1 个连接，抖音 43 次解析/43 个连接、0 拒绝。
  抖音 7 次媒体请求被 Context 阻断，两个平台媒体文件均为 0。

CAP-11 在 POC 安全范围标记 `PASS`。原生 amd64 性能、72 小时、磁盘写满和 Spool 长期
背压归 CAP-12/M5。证据见 `evidence/cap11-security-v3/`、`evidence/cap11-amd64-v1/`、
`evidence/target-environment-v1/` 和 `evidence/cap11-real-browser-v1/`。

## 30. 2026-12-14 B站 CAP-02 真实持续检测与录制

用户以 `cap02-monitor-bilibili-user-20261214-1621` 授权
`https://space.bilibili.com/260295435`，允许在 60 分钟内本地扫码、开播、停止和重新开播，
只执行只读采集，录制上限 1 分钟，媒体保留 0 小时。

- QR 登录和官方 nav 校验通过；后续进程复用加密 Storage State，没有重复扫码。
- 自动绑定解析标准房间号 `8877477`，目标 UID 与房间 UID 均为 `260295435`。
- 最终状态机从 `OFFLINE` 检测到 `LIVE`；相邻成功轮询间隔 `30.606 s`，8 次状态请求
  P95 为 `897.918 ms`。
- 停止直播后连续取得 5 次明确 OFFLINE，首次 OFFLINE 后 `122.493 s` 触发
  `SESSION_ENDED`；活动会话清空。
- B站 `live_status=2` 为“轮播中”，不是正在直播；POC 保留原始 `2` 并归一为
  `OFFLINE`。最终接口回到 `live_status=0`。
- 第一次 60 秒录制因错误要求两个视频分片而标为 FAIL，但生成的 58.616 秒 H.264/AAC
  分片可完整解码。保留原失败证据，修复短录制验收后重录。
- 最终录制 PASS：`60.003 s + 3.011 s` H.264/AAC，1080×1920，ffprobe、packet probe
  和 full decode 全部通过；单上游、11 个 Spool、3 个 PCM16 音频任务。
- 最终 linux/arm64 镜像 `sha256:9e57d233...28ab4` 扫描 751 个包，High/Critical 为 0。
- 测试后已删除 Storage State、密钥、二维码和全部媒体，媒体保留 0 小时。

证据见 `evidence/cap02-monitor-bilibili-real-20261214-1621/`。CAP-02 在 POC 授权正常范围
通过；正式 M1-02 的持久 Supervisor、多目标统计 P95、监控与录制进程隔离仍待实施。

## 31. 2026-12-14 抖音 CAP-02 真实持续检测与录制

用户以 `cap02-monitor-douyin-user-20261214-1650` 授权指定抖音主页，允许在 60 分钟内
本地扫码、开播、下播和再次开播，只执行只读采集，录制上限 1 分钟，媒体保留 0 小时。

- 首张二维码过期后刷新扫码成功；官方页面和当前用户会话校验通过，后续复用加密状态。
- 自动解析目标数字 UID `85846942059`；初始状态为结构完整的 `OFFLINE`，允许
  `web_rid=null`，未访问 `web/enter` 或 FFmpeg。
- 真实观察到多个不同 `provider_session_id`，新开播不合并旧会话。
- 三场会话分别在连续 OFFLINE `122.949 s`、`123.358 s`、`122.572 s` 后结束。
- 最终监控 7 次状态请求 P95 为 `1.021 s`；30 秒轮询加请求 P95 的检测边界约 `31.021 s`。
- 最终 HLS 录制 PASS：`56.362 s` H.264/AAC，720×1280，full decode exit 0；
  2 个 PCM16 音频任务、10 个 Spool、单上游。
- 真实测试发现并修复：监控读取录制 JSON 后传播 FAIL；Spool 上限放宽到 7 秒；
  30 秒音频任务上限放宽到 32 秒。FLV 超时、旧监控误归属、Spool/音频边界失败均保留。
- 最终 linux/arm64 镜像 `sha256:58273f06...d38d` 扫描 751 个包，
  High/Critical 为 0。测试后已删除登录态、密钥、二维码和全部媒体。

证据见 `evidence/cap02-monitor-douyin-real-20261214-1650/`。CAP-02 的双平台 POC 正常范围
通过；正式持久 Supervisor、多目标统计 P95 和 M1-02 仍未完成。

## 32. 2026-12-14 POC-03 最终收口审计

最终验收表、进度账本和证据目录已完成一致性核对：

- `backlog.yaml`、`progress.yaml` 和本报告统一将 POC-03 标记为 `passed`；
- CAP-01、CAP-02、CAP-07、CAP-11、AT-018 在 `progress.yaml` 中的最终主证据路径均存在；
- 每项验收的主证据目录均有 `MANIFEST.sha256`，并已执行 SHA-256 校验；
- 根证据索引已移除“真实后台网络仍待验证”等过期结论，并补齐自身哈希；
- 历史章节中的 `IN_PROGRESS`、`PARTIAL_PASS` 仅表示当时增量，当前结论以本节为准。

审计时当前工作树的 Ruff、格式和 mypy strict 通过；宿主 pytest 为
`202 passed, 7 skipped, 17 subtests passed`。跳过项仅在宿主缺少 Playwright Chromium，
容器内 Chromium 测试已有通过证据。详细命令和最终证据映射见
`evidence/closeout-audit-v1/`。

POC-03 的归档结论为：**PASSED（已声明 POC 范围）**。正式产品 M1-01/M1-02、
CAP-12/M5 和任何真实付费接口仍按各自任务与授权门槛实施。
