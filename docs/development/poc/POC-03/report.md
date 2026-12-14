# POC-03 B站及抖音授权与采集能力验证报告

- 任务：POC-03
- 日期：2026-12-13，首次真实复测与 B站 FLV/HLS、抖音 web/enter 5 分钟录制 2026-12-14
- 阶段A提交：`038bf79`
- 阶段B归档前 HEAD：`1ced117`（并行 M0-01 安全门禁提交；POC-03 不修改 M0/M0-02 代码）
- 关联架构：ARCH-10、15～23、28、67、71～73、76、78、80、81、83
- 关联验收：CAP-01、CAP-02、CAP-07、CAP-11、AT-018
- 阶段A：离线 Fake、Adapter 契约、安全状态机、限频、游标、能力矩阵和容器环境
- 阶段B：已完成两平台真实扫码登录、加密状态保存、新容器恢复、目标解析和有限作品探测
- 阶段B1：离线完成持久化预请求预算守卫、并发、重定向、媒体字节、Fail Closed 和容器重启验证
- 阶段B2：历史页面对话路径已完成；2026-12-14 新授权下完成 B站 FLV、B站 HLS、
  抖音 `web/enter` HLS 各 5 分钟真实录制

POC-03 当前状态仍为 **IN_PROGRESS**。两平台真实登录、加密会话、房间归属和正常直播取流
通过；B站 FLV/HLS 与抖音 `web/enter` HLS 均完成 5 分钟录制。CAP-07 已在 POC-03
内容获取范围通过：B站最近作品、视频/分 P，以及统一归一为图文的 Opus `type=1/0`；
抖音最近作品、分页、视频、图文和文章均有真实验证。CAP-11/AT-018 的真实权限拒绝和长期安全项仍未完成，
因此 POC-03 整体仍为 IN_PROGRESS；平台字幕探测已按 ADR-019 移除。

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
`137 passed, 5 skipped, 15 subtests passed`，真实指定图文
`https://www.bilibili.com/opus/1279068310513647637` 和一条 `type=1` 样本仍待新授权复验。
离线证据见 `evidence/bilibili-opus-unified-image-text-v1/`。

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

Fake Transport 只返回显式合成 DTO，并记录 operation、参数和本地耗时。媒体 access reference 使用 `secret-ref://` 或内部 SecureStr，不在 `repr` 中显示。平台错误统一为 AUTH_EXPIRED、PERMISSION_DENIED、RATE_LIMITED、NETWORK_ERROR、PLATFORM_UNAVAILABLE、CONTENT_DELETED、MEDIA_EXPIRED、UNSUPPORTED_FEATURE、SCHEMA_CHANGED。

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

| ID | 状态 | 说明 |
|---|---|---|
| CAP-01 | **PASS（主动撤销与重新授权范围）** | 两平台真实扫码、AES-GCM Storage State、新容器恢复、平台侧 Web 会话撤销、`AUTH_EXPIRED/UNKNOWN` 阻断和重新扫码恢复通过；自然计时到期未单独等待 |
| CAP-02 | **PASS（授权正常直播范围）** | B站 `room_id=545068`、UID 匹配，FLV 和强制 HLS 各录制 5 分钟通过；抖音 `web_rid=50141210842`、`sec_uid` 匹配，`web/enter` HLS 录制 5 分钟通过 |
| CAP-07 | **PASS（POC-03 内容获取范围）** | B站最近 5 条、2 条视频详情、分 P，以及 `type=1/0` 共 3 条 Opus 统一图文通过；抖音最近 5 条、5 页/57 条增量、2 条视频详情、1 条图文和 1 篇文章通过。B站统一 Opus API，抖音图文使用严格首方 SSR JSON 回退；字幕不采集。ADR-024 分类变更的真实验收待新窗口 |
| CAP-11 | **PARTIAL_PASS** | 最终镜像 High/Critical 为 0，真实 Cookie 密文保存且未进日志、sandbox 开启、无平台写操作；真实权限和过期未测 |
| AT-018 | **NOT_TESTED** | 为避免破坏真实授权，未故意使有效 Cookie 失效；没有受限目标可安全验证 403 |

Fake 结果只验证本地接口和错误路径，不替代任何真实平台能力。

## 7. 阶段B执行边界与未完成项

用户已确认 [真实授权清单](real-authorization-checklist.md) 中的平台、账号、内容范围和资源限制。本次仍未能形成完整验收：

- B站 `7777` 页面返回英雄联盟预约推广页；官方 `getRoomPlayInfo` 复核返回 `live_status=1`，证明不能以推广页推断未直播。媒体 CDN 未获明确授权，预算守卫在下载前拒绝。
- 抖音真实直播返回官方 FLV，H.264 960×540@60fps、AAC 48kHz；受 20 MiB 安全上限截断，完整文件解码和 60 秒 MKV stream copy 未测。
- B站最近 5 条均为视频；用户截图显示投稿页存在“图文 104”，但此次自动探针未解析图文或文章详情。
- 用户截图确认抖音主页存在文章和图文卡片；自动探针最近抓取的 5 条仍均为视频，未完成对应 DTO 解析。
- 没有故意撤销真实 Cookie，也没有访问无权限目标，因此 Cookie 失效及权限不足仍未测。
- 早期探针把全部 XHR 计为业务请求，且两次过期/失败尝试未完整记账。已保存的保守口径在 B站为 777、抖音为 574，超过每平台 300；因此请求预算门禁判为 FAIL，并立即停止后续平台请求。

该统计是当时请求预算实现的失败证据，不能由“分离后的第一方 API 计数较低”抵消。
ADR-015 已于 2026-12-14 修订为平台采集不设请求预算和主机白名单，因此后续复测不再要求
独立请求额度；POC-03 仍需平台、内容和录制验收才能标记 PASSED。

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
- 直播状态监听：`PARTIAL_PASS`（单次确认，持续轮询和 P95 未测）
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
- 自然计时到期未单独等待；真实 403 权限拒绝仍未验证，AT-018 保持 `NOT_TESTED`。
- CAP-01 后续复测已完成用户主动撤销与重新授权：两平台旧 Web 会话均返回
  `AUTH_EXPIRED`，`bind` 保持 `UNKNOWN`，重新扫码后恢复 `VALID`。脱敏证据见
  `evidence/cap01-real-run-20261214-1159/`。真实 403 仍归 CAP-11/AT-018。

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
