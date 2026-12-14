# POC-03 B站与抖音授权及采集能力验证

本目录只实现 POC-03。阶段A为离线 Fake/契约准备；阶段B真实平台验证必须取得用户对平台、
账号、内容范围、测试时长和媒体处置的一份共同授权。ADR-015 于 2026-12-14 修订，平台采集
不设请求次数、媒体字节预算或 CDN 主机白名单，Stage B2/B3 不重复授权。

## 当前范围

- 阶段A：独立 Python/Playwright 容器、PlatformAdapter 候选接口、授权状态机、Fake 错误分类、限频、游标屏障、链接安全解析和能力矩阵。
- 阶段B：在用户明确授权范围内完成两平台真实扫码、AES-GCM Storage State、新容器恢复、目标身份、直播房间绑定、取流和有限作品探测。
- 阶段B1（历史）：曾实现 SQLite 原子预请求预算守卫和媒体主机白名单，并完成本地合成门禁；该实现保留为历史测试，不再作为平台采集运行门槛。
- 阶段B3：作品采集统一到正式 Adapter 语义。抖音在授权浏览器中拦截首方作品列表/详情
  JSON；B站通过加密会话直接请求首方动态和视频详情。平台字幕探测已移除。离线通道与契约已实现，
  2026-12-14 真实 B3 已取得两平台部分样本，结果见
  `docs/development/poc/POC-03/evidence/real-run-20261214-1047/`。
- 阶段B历史遗留：直播媒体录制、图文/文章/分P、真实 Cookie 失效和权限不足验证；
  已由共同授权信封允许复测，实际通过前 POC-03 不得标记 PASSED。
- 不会实现：M1/M2 业务模块、平台写操作（关注/评论/点赞/投币/收藏）、验证码绕过、DRM/访问限制绕过、真实付费 AI。

## 可复现执行

```bash
./scripts/poc03_offline_check.sh /tmp/finintel-poc03-stage-a
./scripts/poc03_stage_b_security_gate.sh /tmp/finintel-poc03-stage-b-security
./scripts/poc03_stage_b1_budget_container_gate.sh /tmp/finintel-poc03-stage-b1-container
```

默认目标为 `linux/arm64`。验证另一架构时设置：

```bash
POC03_PLATFORM=linux/amd64 POC03_IMAGE=finintel-poc03:amd64 \
  ./scripts/poc03_offline_check.sh /tmp/finintel-poc03-amd64
```

脚本构建由固定 Playwright 基础镜像 digest 派生的独立镜像，并在：

- 非 root UID/GID `10001:10001`
- 只读根文件系统
- `cap-drop=ALL`
- `no-new-privileges`
- 无网络
- Chromium sandbox 保持启用

条件下运行 Ruff、mypy、pytest、两个平台 Fake 契约、能力矩阵、参考资料门禁和 Chromium本地内容 smoke。

安全门禁会构建 linux/arm64 测试镜像并运行 Docker Scout；仅当 High 和 Critical 均为 0 时才允许真实授权测试。

真实页面执行器使用参数数组启动固定容器命令，不拼接 Shell 命令：

```bash
# 新 Stage B2 房间绑定/直播发现/录制：无请求预算和主机白名单
export POC03_APPROVAL_REFERENCE=explicit-user-approval-record
./scripts/poc03_stage_b2_run.sh auth bilibili TARGET CREDENTIAL_ID OUTPUT_DIR STATE_DIR MEDIA_DIR
./scripts/poc03_stage_b2_run.sh auth douyin TARGET CREDENTIAL_ID OUTPUT_DIR STATE_DIR MEDIA_DIR
./scripts/poc03_stage_b2_run.sh bind bilibili TARGET CREDENTIAL_ID OUTPUT_DIR STATE_DIR MEDIA_DIR
./scripts/poc03_stage_b2_run.sh bind douyin TARGET CREDENTIAL_ID OUTPUT_DIR STATE_DIR MEDIA_DIR
./scripts/poc03_stage_b2_run.sh discover bilibili TARGET CREDENTIAL_ID OUTPUT_DIR STATE_DIR MEDIA_DIR
./scripts/poc03_stage_b2_run.sh discover douyin TARGET CREDENTIAL_ID OUTPUT_DIR STATE_DIR MEDIA_DIR

# 取得持续检测授权后：30 秒轮询，首次 LIVE 录制一次；仅测状态转变时关闭录制
POC03_MONITOR_MAX_SECONDS=3600 POC03_MONITOR_RECORD=1 \
  ./scripts/poc03_stage_b2_run.sh monitor douyin TARGET CREDENTIAL_ID OUTPUT_DIR STATE_DIR MEDIA_DIR
POC03_MONITOR_MAX_POLLS=10 POC03_MONITOR_RECORD=0 \
  ./scripts/poc03_stage_b2_run.sh monitor bilibili TARGET CREDENTIAL_ID OUTPUT_DIR STATE_DIR MEDIA_DIR

# 历史 Stage B 登录/作品路径仍依赖旧的预算守卫，仅用于复现，不作为新授权门槛
export POC03_AUTHORIZATION_ID=historical-budget-fixture
./scripts/poc03_stage_b_run.sh login bilibili TARGET CREDENTIAL_ID OUTPUT_DIR STATE_DIR
```

Stage B2/B3 的用户执行入口默认启用统一会话引导：

1. 检查 `STATE_DIR/sessions` 中当前平台、当前凭证 ID 对应的 AES-256-GCM Storage State。
2. 使用平台官方接口和当前目标页校验已有登录态。
3. 有效时直接复用，不生成二维码；缺失、过期或密文无法解密时才打开对应平台扫码。
4. 扫码成功后原子替换加密状态；扫码取消、超时或保存失败不会覆盖上一份可用状态。
5. 同一凭证的检查和扫码由文件锁串行化，避免并行任务重复弹出登录。

默认 `POC03_AUTO_LOGIN=1` 且登录等待上限为 900 秒；可用 `POC03_AUTO_LOGIN=0` 或
`POC03_LOGIN_TIMEOUT=<seconds>` 显式调整。暂时性网络错误和权限不足不会被误判为登录过期，
因此不会无故要求重新扫码。

仍可显式执行只做登录检查/授权的入口：

```bash
./scripts/poc03_stage_b3_login.sh \
  bilibili TARGET CREDENTIAL_ID OUTPUT_DIR STATE_DIR poc03-common-20261214-01
```

该入口同样先复用有效状态，只有必要时才扫码。登录结果中的 `auth_source=STORED` 表示直接
复用，`auth_source=QR_SCAN` 表示本次完成了扫码并更新状态。随后执行只读内容探测：

```bash
./scripts/poc03_stage_b3_run.sh \
  bilibili TARGET CREDENTIAL_ID OUTPUT_DIR STATE_DIR poc03-common-20261214-01
```

抖音使用相同的 `stage_b3_login.sh` 和 `stage_b3_run.sh`，但运行时由目标主页实际触发
`/aweme/v1/web/aweme/post/` 及详情请求，只接受这三个作品接口的 2xx JSON 响应。B站执行器
不解析页面 DOM：投稿视频直接请求 `/x/space/wbi/arc/search`，投稿图文请求
`/x/polymer/web-dynamic/v1/opus/feed/space`，详情分别使用 view 与 OPUS detail API。
两者输出同一套作品、分页、身份、错误和采集通道证据。

Stage B3 结果区分两个状态：

- `target_status`：本次主页身份、目标发现、类型判定和详情读取是否完成；对外兼容字段
  `status` 与它保持一致。
- `acceptance_status`：整套 POC 内容能力样本是否齐全。B站图文验收按 ADR-028 只要求
  从目标 UID 的最近 Opus 中动态发现并读取最新新版图文；抖音仍要求视频、图文、文章
  样本。`1279068310513647637` 仅为新版图文识别示例，不是固定验收 ID。

`acceptance_evidence` 保留完整验收布尔值；`target_evidence` 只记录本次目标是否完成。
未覆盖其他类型时，目标成功仍为 `PASS`，而整套验收可以独立显示 `PARTIAL_PASS`。

`POC03_DETACH=1` 可让扫码流程在后台等待；二维码只在本地输出目录短暂存在，匹配成功后由程序删除。
正常 B2/B3 数据命令会在需要时自动进入同一扫码流程，不必在每次鉴权失败后单独重跑登录命令。

Stage B2/B3 新执行器只要求一份共同授权信封的批准引用用于审计关联，不创建预算数据库，
不要求逐域名审批或两阶段重复授权。
请求数、请求分类、主机和媒体字节仍可记录为非阻断遥测。旧的 `budget_cli` 和 SQLite 证据只用于
复现 Stage B1 历史结论。

### 直播房间与授权 BrowserContext 取流

- `bind` 只解析并校验账号/直播间，不接受人工房间号。B站从账号资料和官方房间接口取得
  标准 `room_id`，不处理短号。
- 抖音按 ADR-029 执行：主页首方资料保存 `sec_uid` 和数字 `platform_user_id`；先按数字
  UID 查询开播状态。未开播时允许 `web_rid=null`；开播后由当次 `provider_room_id` 经
  首方 `reflow` 校验并解析长期 `web_rid`。状态/reflow 失败不会清空已有绑定，
  `provider_room_id` 仅表示当前一场直播。
- `discover` 在 UID 状态、reflow 身份和 `web/enter` 状态均通过后解析媒体；`record`
  再进入既有单上游录制。
- `monitor` 启动时解析一次目标身份，随后按默认 30 秒轮询直播状态；首次 LIVE 调用
  现有取流/录制链路。同一 `provider_session_id` 只允许一次录制尝试，会话变化后才可
  新录。事件和 P95 请求延迟写入 `{platform}-live-monitor.json`。POC 录制为同步执行，
  正式并行 Supervisor 属于 M1-02。
- B站直播由授权 `BrowserContext.request` 请求官方 `getRoomPlayInfo` API。
- 抖音 UID 状态和 `room_id → reflow` 均由授权 BrowserContext 请求首方 API。确认 LIVE
  并取得/校验 `web_rid` 后，授权 Chromium 打开该直播间，平台页面自身生成
  `/webcast/room/web/enter/`；Adapter 只截取精确路径 JSON，不解析直播 DOM，不监听推荐流
  或写操作。媒体资源在页面 context 中被阻断，JSON 再交给本地 relay 和 FFmpeg。

ADR-026 已取代 ADR-023 的纯 HTTP 主路径；纯 HTTP/本地 `a_bogus` 仅保留为历史离线兼容
探针。作品获取继续使用授权 Chromium：B站通过 BrowserContext 请求首方 API，抖音由页面
触发并截取首方作品 JSON；Stage B3 证据会记录
`browser_used_for_publication_acquisition=true`。

当前离线完整检查已通过：Ruff、format、mypy strict、`202 passed, 7 skipped,
17 subtests passed`。跳过项是本机缺失 Playwright Chromium 的既有测试。
2026-12-14 新授权复测已通过 B站 FLV、B站 HLS、抖音 `web/enter` HLS 各 5 分钟录制，
并完成 CAP-07 双平台作品探测：B站最近 5 条、视频/分 P，以及通过独立 Opus 候选池动态
发现的新版图文；抖音最近 5 条、5 页/57 条增量、视频、图文和文章。
ADR-028 真实复验结果为 B站 `target_status=PASS`、`acceptance_status=PASS`。
平台字幕能力已按 ADR-019 移除。
ADR-029 首次真实复验已取得主页数字 UID，但直播状态响应未包含目标用户，按
`SCHEMA_CHANGED/UNKNOWN` 停止，未进入 reflow 或录制；证据见
`docs/development/poc/POC-03/evidence/cap02-uid-status-real-run-20261214-1455/`。
后续离线诊断已将“结构有效但目标缺失”改为独立的 `TARGET_ABSENT`，并支持在显式运行时
比较登录态与无登录 Storage State 的状态/reflow 响应；平台状态仍保持 `UNKNOWN`。见
`docs/development/poc/POC-03/evidence/douyin-status-shape-diagnostics-v1/`。
同一授权会话的双目标真实对照进一步确认：已开播目标存在状态记录，明确未开播目标在两种
上下文中均无目标记录，未观察到 Schema 或 Cookie 上下文异常。ADR-030 已获批准并将结构
完整的无目标记录映射为 `OFFLINE`；空 `data`、结构损坏和异常仍保持 `UNKNOWN`。见
`docs/development/poc/POC-03/evidence/cap02-uid-status-compare-real-run-20261214-1543/`。
离线实现证据见 `docs/development/poc/POC-03/evidence/adr-030-v1/`。
第二个抖音目标随后完成真实 UID 状态、reflow、`web_rid`、`web/enter` 和 5 分钟 HLS
录制；第一次遭遇 CDN 分片/时间戳错误，顺序重试后 PASS。证据见
`docs/development/poc/POC-03/evidence/cap02-uid-status-live-real-run-20261214-1508/`。
POC-03 继续保持 `IN_PROGRESS`。

B站最新持续检测与录制证据见
`docs/development/poc/POC-03/evidence/cap02-monitor-bilibili-real-20261214-1621/`：
OFFLINE→LIVE、状态 P95 897.918 ms、连续 OFFLINE 122.493 秒后结束会话，以及
1 分钟 H.264/AAC 完整解码录制通过。

抖音最新持续检测与录制证据见
`docs/development/poc/POC-03/evidence/cap02-monitor-douyin-real-20261214-1650/`：
数字 UID、多次 provider 会话隔离、连续 OFFLINE 122～123 秒后结束会话，以及
1 分钟 HLS H.264/AAC 完整解码录制通过。

CAP-07 收口步骤见 `docs/development/poc/POC-03/cap-07-content-validation.md`。

## 参考代码门禁

`fixtures/references.yaml` 固化 POC-00 的三个 reference commit 与复用门禁。`douyin-monitor`
无 LICENSE，禁止复制源码；`bili-video` 仅参考逻辑，不复制依赖或写操作；
`DouyinLiveRecorder` 的主体仍仅作逻辑参考，只有 `src/ab_sign.py` 经 ADR-023 审计、记录
MIT NOTICE/SHA-256/golden fixture 后改写为本地纯 Python 模块。关闭 TLS、硬编码 Cookie
和 shell 字符串继续禁止。

ADR-029 追加参考 `Johnserf-Seed/f2@f6be8c0ffba9a127075bbeafe4838716650b6325`
（Apache-2.0）的数字 UID 直播状态、`room_id → reflow → owner.web_rid` 和
`web_enter_uses_web_rid` 行为；只登记固定 commit、字段与调用顺序，不复制源码、签名实现或
运行时依赖。

补充参考：用户指定的
[smh961206/DouyinLiveRecorder](https://github.com/smh961206/DouyinLiveRecorder/commit/f731dd283fa3035695d809e9829a56c90ac959af)
固定为 `master@f731dd283fa3035695d809e9829a56c90ac959af`，MIT License（Copyright 2025
Hmily）。GitHub 元数据未标记 fork，但源码头部保留上游 `ihmily` 信息；因此按独立来源
审计，参考 `src/spider.py`、`src/stream.py`、`src/room.py`、`src/ab_sign.py`、
`src/douyin_updates.py`、`src/douyin_browser_posts.mjs`、`src/bilibili_updates.py` 和
`src/bilibili_network.py` 的接口行为。禁止直接复制固定 Cookie、关闭 TLS、Shell 执行、
作品 DOM 推断或未审计的签名实现。

B站直播逻辑重点参考同一仓库的 `src/spider.py`、`src/stream.py` 和
`src/bilibili_network.py`：`room_init` 房间身份/状态、`getRoomPlayInfo` 播放结构、
旧 `playUrl` 回退、主播名称与 H5 标题。参考代码中的全局 `CERT_NONE`、固定 Referer、
固定 Cookie 以及异常后返回空主播/未开播均禁止沿用；POC 继续执行 UID 强制校验、TLS
校验和显式错误映射。

## 真实阶段结果

用户已确认 [真实授权清单](../../docs/development/poc/POC-03/real-authorization-checklist.md)。阶段B实机结果见：

- [阶段B实施结果](../../docs/development/poc/POC-03/evidence/stage-b/stage-b-summary.json)
- [B站能力矩阵](../../docs/development/poc/POC-03/evidence/stage-b/matrices/bilibili.capability-matrix.md)
- [抖音能力矩阵](../../docs/development/poc/POC-03/evidence/stage-b/matrices/douyin.capability-matrix.md)

当前：CAP-01 在平台侧主动撤销与重新授权范围通过；CAP-02 在 POC 授权正常范围通过，
B站已完成 OFFLINE→LIVE、1 分钟录制、连续 OFFLINE 122.493 秒后结束会话，抖音已完成
UID→reflow→`web/enter` 5 分钟录制；30 秒单飞轮询、异常不误判下播和会话切换已覆盖；
CAP-07 在 POC-03 内容获取范围通过；CAP-11 已在 POC 安全范围通过，
AT-018 在公开目标范围内通过：离线 403/401 分离、失败不覆盖旧状态，以及既有真实主动撤销、
单次扫码和恢复均有证据；正式 M1-01 生命周期仍未实现。历史 Stage B 的 `777/300`、
`574/300` 预算统计保留为证据，但 ADR-015 修订后不再作为通过/失败门槛。

CAP-11 当前保留规范直链校验、平台会话作用域、Chromium 受控出口代理、本地 DNS 重绑定、
异常文本脱敏、媒体响应头和中间文件名边界。ADR-033 明确不支持平台短链，短链在产生网络
请求前拒绝。无网络只读容器为 `206 passed, 17 subtests passed`。B站和抖音真实公开目标
已使用本人扫码会话和受控代理完成后台网络验证，媒体请求被阻断且落盘为 0。
linux/amd64 已通过 QEMU 仿真兼容性验证，当前目标机器 Docker bridge、DNS/TLS、只读
非 root 容器和卷写入通过。原生性能和长期运行归 CAP-12/M5。
ADR-032 取消真实 403 验收门槛，403 失败语义继续由
离线测试保证，验收记录见
[`cap-11-security-validation.md`](../../docs/development/poc/POC-03/cap-11-security-validation.md)。
真实平台浏览器后台网络和目标部署网络所需输入见
[`cap11-real-and-deployment-validation-plan.md`](../../docs/development/poc/POC-03/cap11-real-and-deployment-validation-plan.md)。

Stage B1 只在本地验证历史请求预算组件，不改变上述真实平台结论。结果见
`docs/development/poc/POC-03/stage-b1-report.md`、正式 ADR-015 和 Stage B2/B3
复测授权清单。Stage B2/B3 已由 `poc03-common-20261214-01` 授权，有效截止
`2026-12-14T06:24:08+08:00`。用户随后以 `poc03-user-20261214-1047` 重新授权
`10:47～12:47`，完成双平台正常直播取流/录制和部分作品样本；完整验收前仍保持
`IN_PROGRESS`。

真实测试前继续覆盖公共地址校验、DNS rebinding、逐跳重定向、跨主机凭证隔离、浏览器
后台网络、FFmpeg loopback 中继、超时、并发媒体、录制时长和在途取消。Stage B2、B3
共用一份授权信封：

- `docs/development/poc/POC-03/real-authorization-checklist-stage-b2-b3.md`

内容列表、详情、分页和图文/文章候选接口及许可证门禁见
`docs/development/poc/POC-03/evidence/stage-b2/capture-interface-reference.md`；
这些是 POC 候选契约，不代表 M1/M2 已实现或平台 API 已稳定兼容。

用户补充的真实页面截图进一步确认：B站投稿页存在 104 条图文，抖音主页存在文章和图文卡片，
两个目标直播间当前均未直播/未开播。截图只证明 UI 和离线状态，不替代自动解析与媒体录制。

历史阶段B2直播结果：B站 `7777` 页面为推广态，但官方 `getRoomPlayInfo`
返回 `live_status=1` 及 HTTP-FLV/HLS 描述；当时媒体 CDN 未通过白名单，媒体捕获保持
`BLOCKED`。抖音 `352031498645` 返回真实 H.264/AAC FLV，并受当时 20 MiB 上限截断捕获，
`PARTIAL_PASS`。ADR-015 修订后需要重新运行受控样本，不能把历史截断样本当作完整录制通过。
