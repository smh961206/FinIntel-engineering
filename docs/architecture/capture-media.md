# FinIntel · 平台采集与媒体处理架构 V0.3

- 日期：2026-12-14
- 状态：ARCH-15～ARCH-28 已确认；POC-01 已验证本地合成媒体与 linux/arm64 容器链路，ADR-013 已接受。ADR-016 已接受直播房间自动绑定、人工覆盖与取流前校验；POC-03 离线候选已通过 fixture/单元测试，正式产品实现和真实平台验证尚未开始。真实平台协议、linux/amd64、磁盘/Spool 长期背压及 72 小时仍保留后续门槛。
- 上游：PRD V1.2.8、UI/UX V1.1、ADR-016、总体架构 V0.4（ARCH-01～42 已确认，队列和 Embedding 实现待 POC）。
- 范围：FR-01～04、BR-01/03/06/07/09/10/12/14，3–5 位真实博主，每位可同时监听两个平台的直播和作品；最多 5 路直播的设计目标。不支持本地文件导入。仅处理获授权且允许采集、录制的内容；不绕过访问控制、DRM、验证码或限频。

## 1. 进程及模块职责

```mermaid
flowchart TD
  API[API: config and login commands] --> PG[(PostgreSQL)]
  PG --> C[Collector Runtime]
  C --> AUTH[Auth Manager / isolated Playwright]
  C --> A[Platform Adapter]
  A --> P[Bilibili / Douyin permitted interfaces]
  C --> LM[Live Monitor / Session Manager]
  C --> PM[Publication Monitor / Import]
  LM --> F[FFmpeg Supervisor]
  F --> S[Sealed media segments]
  S --> FS[(Media Store)]
  S --> SP[Audio spool / extraction]
  PM --> D[Download / validation / fingerprints]
  D --> FS
  D --> DD[Dedup and publication association]
  SP --> O[Transactional outbox]
  DD --> O
  O --> W[AI workers]
  W --> PG
  W --> FS
  PG --> API
```

Collector 不执行长耗时 LLM 请求；监控、录制、下载、媒体后处理分别受并发限制。下载与指纹计算可使用 capture 队列的专用 worker（共享后端代码及镜像），不得占用直播监管的事件循环或实时 ASR 容量。Scheduler 负责调度、过期 lease 对账、清理和备份；Worker 负责 ASR/OCR、分析与索引。数据库记录业务状态，SSE 从持久事件更新 UI。无新增必需常驻中间件。

## 2. 平台适配器及能力发现

`PlatformAccount` 是被监控账号；`PlatformCredential` 是用户主动授权的本地会话，两者独立。平台账号绑定真实博主，默认每平台一套用户授权；禁止将博主 ID 等同于授权账号 ID。每个适配器维护 capability matrix（SUPPORTED / NEEDS_AUTH / NEEDS_PERMISSION / UNSUPPORTED / UNVERIFIED），包括身份解析、直播状态、直播媒体、作品分页、作品详情、媒体解析、文章和链接导入。能力以实际授权和测试为准，不以存在公开 API 文档作为可用证明。

```python
class PlatformAdapter(Protocol):
    async def capabilities(self) -> PlatformCapabilities: ...
    async def check_auth(self) -> AuthStatus: ...
    async def resolve_creator(self, url: str) -> CreatorProfile: ...
    async def get_live_status(self, account: PlatformAccount) -> LiveSnapshot: ...
    async def resolve_live_media(self, session: LiveSession) -> MediaDescriptor: ...
    async def list_publications(self, account: PlatformAccount, cursor: str | None = None) -> PublicationPage: ...
    async def get_publication(self, publication_id: str) -> PublicationDetail: ...
    async def resolve_publication_media(self, publication: PublicationDetail) -> list[MediaDescriptor]: ...
```

类型为内部 DTO 草案，不是外部 API。`LiveSnapshot`: platform, account_id, room_id, provider_session_id?（仅语义已验证才用）, state=LIVE/OFFLINE/UNKNOWN, observed_at, started_at?, title?, evidence_kind。`PublicationPage`: items, next_cursor?, has_more, observed_at。`PublicationDetail`: platform ID、类型、平台发布时间/更新时间（可缺失）、标题、文案、原始 URL、结构化正文、图片顺序、分 P、引用/转发关联、可用媒体描述。`MediaDescriptor`：实际授权范围、类型、编码/协议（可未知）、有效期（可未知）、仅 Collector 可解析的敏感临时引用；禁止把签名 URL 或 Cookie 直接传入普通 DB 记录、队列或浏览器。

作品采集通道按 ADR-017 固定，并由 Adapter 隐藏平台差异：

- 抖音由已授权浏览器加载目标主页，只截取 `/aweme/v1/web/aweme/post/`、
  `/aweme/v1/web/aweme/detail/` 和 `/aweme/v1/web/user/profile/other/` 的 JSON 响应；
  不解析推荐卡或作品 DOM，不执行页面提供的任意代码。
- B站通过 Chromium BrowserContext 的授权请求上下文直连首方 API，不解析投稿 DOM：投稿
  视频使用 WBI 签名
  `/x/space/wbi/arc/search`；投稿图文使用 `/x/polymer/web-dynamic/v1/opus/feed/space`；
  视频详情使用 view API，图文/文章详情使用 OPUS detail。不得使用空间动态
  `/x/polymer/web-dynamic/v1/feed/space` 作为投稿发现入口。平台字幕探测已按 ADR-019
  移除；失败不得推进持久游标。
- B站所有 Opus 对 Adapter 统一输出 `IMAGE_TEXT`，包括详情 `type=1` 的历史专栏形态；
  `opus_type`、`legacy_article_id` 和 `source_major_type` 保留在来源元数据。抖音文章
  继续使用 `ARTICLE`。
- 两个平台都使用授权 Chromium 参与作品获取，但网络模式不同：B站是
  `BROWSER_CONTEXT_REQUEST`，抖音是 `PAGE_RESPONSE_INTERCEPTION`。两者必须复用同一
  加密凭证、目标身份校验、`PublicationPage`/`PublicationDetail`
  语义及统一错误映射。业务层不得直接调用 URL 或读取平台原始字段。

错误统一：AUTH_EXPIRED、PERMISSION_DENIED、RATE_LIMITED、NETWORK_ERROR、PLATFORM_UNAVAILABLE、CONTENT_DELETED、MEDIA_EXPIRED、UNSUPPORTED_FEATURE、SCHEMA_CHANGED。带 retryable、retry_after?、脱敏 message 与 trace_id。授权错误、限流、无响应均映射 UNKNOWN，不等于 OFFLINE/空列表。优先官方授权接口、允许的用户会话访问；不支持则降级为明确不可用或手动授权操作。HTTP 客户端域名/跳转检查、超时、平台级限频、并发限制；遇限频按 Retry-After 或指数退避加抖动，不换账号/IP 规避。Schema 异常使用脱敏 fixtures 回归测试，不无限重试。

### 2.1 直播房间绑定

添加平台账号后立即异步尝试自动绑定直播间，失败不阻塞账号保存。当前只有自动模式，
不提供人工房间号输入或 `MANUAL` 覆盖。

- B站以空间 UID 为稳定身份，自动结果只保存官方房间接口返回的标准 `room_id` 并校验
  `data.uid == external_uid`；不读取或保存短号。
- 抖音以 `sec_uid` 为稳定身份，并从授权主页首方资料保存数字 `platform_user_id`。
  先按数字 UID 查询直播状态；未开播允许 `web_rid` 为空，状态失败为 `UNKNOWN`。
  开播后用当次 `provider_room_id` 经首方 reflow 校验身份并解析长期 `web_rid`。
  单次 `provider_room_id` 只写入直播会话，不能冒充长期绑定。
- B站直播由授权 Chromium `BrowserContext.request` 调用官方
  `getRoomPlayInfo` API。
- 抖音直播在 UID 状态和 reflow 均确认 LIVE 后，由授权 Chromium 打开长期 `web_rid`
  对应直播间，由平台页面自身生成
  `/webcast/room/web/enter/` 请求；Adapter 只截取该精确路径的 2xx JSON，校验主播
  `sec_uid`、`status=2`、`stream_url` 和 ORIGIN FLV/HLS。不得解析直播 DOM、监听推荐流
  或执行页面任意脚本。页面媒体资源被阻断，媒体仍交给本地 relay/FFmpeg。
- 空响应、页面超时、风控、缺少 `stream_url` 和解析异常必须显式报错，不得返回空主播对象。
- 未验证候选不得创建直播会话或启动 FFmpeg。完整状态机、数据/API/UI 契约及验收见
  `docs/architecture/live-room-binding-v2.md`。

上述为 ADR-026 的授权浏览器路径。ADR-102 后抖音另有经批准的受控签名直连，限定官方接口、
授权状态、主播归属及传输租约；不恢复 ADR-023 的旧通用路径。匿名媒体与凭证接收范围分开。

## 3. 扫码授权与凭证生命周期

默认在 Collector 启动按需隔离 Chromium context，用户从 Web UI 请求短时 login session；只展示平台官方登录页的必要二维码图像/交互，不允许任意远程浏览、第三方密码输入或公开 CDP/VNC。若平台确需人工交互，使用仅本机可访问的限时授权视图作为 POC 备选，非默认开放服务。确认登录必须通过授权有效性及身份检查，不依据二维码消失；二维码过期允许重新生成。授权态状态：UNCONFIGURED → AUTHORIZING → VALID；EXPIRED/REVOKED/ERROR 独立；取消/超时关闭 context 并清除临时文件，失败不覆盖原有效凭证。建议登录会话 TTL 5 分钟可调。每个平台单独 context、凭证版本、账号身份与作用域；授权检查启动时及周期执行（建议 30 分钟，受平台规则限制），请求遇鉴权错误触发即时检查；无主动模拟登录或自动绕过人机校验。

Playwright `storage_state` 可以包含 Cookie、localStorage，按需包含 IndexedDB；sessionStorage 不会自动持久化，不能假定保存态在容器重启后一定有效。只收集所需的授权状态；默认在内存序列化，使用 AEAD（AES-GCM 候选，每次唯一随机 nonce，绑定 platform/credential/version）加密持久化。密钥由独立只读 secret 挂载，数据库仅保存密文/版本/状态或密文引用，密钥不随普通数据库备份或源码分发。明文临时态尽量只存在内存，确需落盘则私有 tmpfs/0600 且清除。禁止凭证、登录二维码、带签名 URL 进入日志、SSE 普通事件、AI 请求、导出；账号检查返回脱敏摘要。会话更新使用版本 compare-and-swap，避免旧会话覆盖新会话。重新登录唤醒授权等待任务；已有可合法继续录制的流不因凭证失效强制结束，若流不再可用则暂停并记录缺口。退出/撤销后停止新授权访问；恢复备份时缺失解密密钥须重新扫码。

ADR-021 进一步规定：Collector 启动或任何数据 Adapter 开始请求前，必须先读取并检查已保存的
加密登录态；有效时直接复用，进程/容器重启不要求再次扫码。仅缺失、明确过期或无法解密时
创建一个短时扫码会话。正式接口、Collector 专用 ciphertext 数据库角色、AuthSession 单飞
和 CAS 实施门槛见 `docs/architecture/platform-session-lifecycle.md`，当前尚未实现。

## 4. 监控与直播状态机

建议正常状态 30 秒轮询直播、5 分钟轮询作品（平台限制优先），每目标最多一个在途状态查询；启动错峰、网络超时、退避及慢任务隔离；若官方允许订阅事件，可用事件驱动触发后再确认，轮询作为校验。平台状态 LIVE/OFFLINE/UNKNOWN 与业务会话 ACTIVE/SUSPECT_END/FINALIZING/CLOSED/INTERRUPTED、录制状态 STARTING/RECORDING/RECONNECT_WAIT/STOPPED/FAILED、AI 各阶段状态独立。`last_success_at`、`last_media_at` 分开；无新媒体不代表下播。

```mermaid
stateDiagram-v2
  [*] --> IDLE
  IDLE --> ACTIVE: confirmed LIVE / create or recover session
  ACTIVE --> SUSPECT_END: confirmed OFFLINE
  SUSPECT_END --> ACTIVE: same session LIVE again
  SUSPECT_END --> FINALIZING: continuous confirmed offline >=120s
  ACTIVE --> FINALIZING: provider session changed or explicit confirmed end
  FINALIZING --> CLOSED: seal media / enqueue final jobs
  CLOSED --> ACTIVE: new provider session
  ACTIVE --> INTERRUPTED: prolonged unknown / manual recording stop as appropriate
  INTERRUPTED --> ACTIVE: identity confirmed / resume allowed
  INTERRUPTED --> FINALIZING: confirmed end or explicit user close
```

图中 INTERRUPTED 为会话采集受阻的状态，不等于下播；手动停止仅改变录制意愿和录制状态，若平台仍 LIVE 则会话仍可保持 ACTIVE，不自动再录直到用户恢复或下一场。120 秒离线须由连续成功的 OFFLINE 观察支持，UNKNOWN 中断连续确认。断流重试建议 2/5/10/20/30 秒并受平台限制；不以等待期长短直接判定直播结束。优先使用经验证的 provider_session_id；缺失时以同账号、房间、可信开播时间、最近连续状态及 5 分钟恢复候选窗口综合判断。会话标识变化即分开；房间 ID 非会话 ID；窗口内出现明确新开播证据仍新建；不确定则人工关联或保守独立记录。已封存会话迟到媒体可产生补充版本，不覆盖原始报告。各平台独立轮询并显示开播状态。若两个平台同时开播，分别创建会话并独立录制；关闭直播监控仅影响目标账号。同一平台账号的活动会话和有效录制权唯一（ADR-162），手动导入同样遵守该防重约束。

并发：DB 业务唯一约束 + 按平台账号的 recording lease + fencing token 防重复开录；进程监管子进程 PID/启动身份/进程组；重启先清理或确认孤儿进程，再接管会话并新建 recording_run，不覆盖旧文件。不能仅凭 lease 过期就为同一账号启动新的 FFmpeg；无法确认旧进程终止则标记冲突。显式用户停止/暂停配置持久化。平台不可用且已长时间断流时告警并标记 INTERRUPTED，不假称下播；提供手动关闭会话、生成部分报告的能力。

## 5. 录制与媒体管道

每场直播只建立一路默认授权源媒体输入。RecorderSupervisor 负责 FFmpeg 启动、进程组、进度、stderr 脱敏、磁盘检查、超时、优雅退出（先请求退出/TERM，超时后 kill）与 orphan recovery；使用参数数组执行，不经 shell 拼接；敏感输入引用仅在授权进程范围内使用，限制进程检查权限，不记录完整命令。优先 stream copy（无需重新编码）。首选分段 Matroska（MKV，兼容性 POC）；源协议/编码不支持时评估 TS 或 fMP4，禁止假定所有源能直接封装或浏览器播放。建议录制 chunk 60 秒目标、按真实关键帧边界封存，尾片可更短。源重连/编码变化新建 recording_run 和 discontinuity，不直接无条件 concat。原始录像采用分片清单管理；浏览器播放采用授权的派生 HLS（优先兼容 H.264/AAC；仅在必要时转码），回放和播放器失败不得阻断录制。可选按需合并导出，按实际编码兼容决定 remux 或转码。保留媒体原始信息、分片真实时长、校验和，不保证录制从主播实际开播时刻开始。

低延迟音频路径沿用 ADR-013 的单路上游约束。每场直播只建立一个逻辑上游媒体源，允许断线后的串行重连和有限 HLS 分片请求，同一逻辑源不得并发复制。RecorderSupervisor 驱动同一上游 FFmpeg 以 stream copy 写 60 秒目标 MKV，并写默认 6 秒、有容量上限的本地 MPEG-TS Spool。独立 Audio Worker 只消费已封存的本地 Spool，以五片为窗口，遇缺口拆批，按实际样本数生成 16 kHz、单声道、PCM16 WAV。完整窗口目标约 30 秒，实际 ASR 任务按下文切分后的音频逐片创建，尾片按真实长度提交。

不得把可能阻塞的 ASR、HTTP、FIFO 或其他外部输出直接挂到上游 FFmpeg。POC-01 已实测该做法会把音频阻塞传播到视频生产。Audio Worker 阻塞、退出或积压时，上游录像继续。Worker 只能从持久 Spool 有限积压并有界恢复，不能使用无限内存队列。Audio Worker 或 Spool 损坏时，可从未清理的录像分片补提取。Spool 容量、高水位、最老数据年龄和积压字节须受磁盘保护约束，容量与长期背压参数由 M2-04/M5-03 实测确认。播放派生及 ASR 不阻塞源录制。

时间轴：区分直播实际开始（未知可空）、首次捕获 UTC、recording_run 起点、源 PTS/时间基、连续媒体偏移与会话偏移。会话偏移以首次捕获为 0 并记录断流空洞；断流时缺失区间记录起止、原因和时间估计精度，不虚构内容。视频分片记录实际 PTS/持续时间，音频以样本计数/采样率计算时长并映射到 run；不以序号乘固定分片长度替代真实边界。原始媒体和浏览器 HLS 派生物分别保存映射，跳转只在存在可信映射且媒体可用时启用。UTC 持久化，UI 转 Asia/Shanghai。无精确平台开始时间则不得假装显示完整直播时间。

文件一致性：写临时文件（或记录 WRITING 状态），关闭后 ffprobe/格式检测、大小/hash 验证、同文件系统 atomic rename、必要 fsync，再事务写 artifact/segment + outbox。DB 与文件系统不同事务，启动扫描补偿：已封存未入库可根据可信 manifest/idempotency key 补登记；DB 有记录但文件缺失标记 MISSING；未封存文件隔离/尽可能修复并标记 PARTIAL。使用生成 ID 路径、受限根目录、禁止符号链接越界；不以标题作为路径。ffprobe/图片解码均限制资源和超时，不信任外部媒体。

## 6. DeepSeek ASR 准实时管道

2026-12-13 查阅的接口为 `POST https://api.deepseek.com/v1/tools/asr`，通过 multipart file 非流式提交，支持 PCM16 WAV 或 Ogg Opus，最长 120 秒、最大 8 MiB，返回 request_id、text、duration_ms。当前提交单声道 16 kHz PCM s16le WAV，30 秒约 960000 字节加 WAV 头。按实际长度提交，不主动重叠音频。校对可读相邻文字上下文，不补写未识别语音。早期 15–60 秒可调和 1–2 秒重叠仅为历史候选，未作为现行分片策略。

按 [ADR-188](../adr/ADR-188.md)、[ADR-200](../adr/ADR-200.md) 和 [ADR-304](../adr/ADR-304.md)，应区分解码批次、识别分片和请求次数。

1. [派发器](../../backend/src/finintel/recording/dispatch.py)核对真实音轨包时钟和解码样本数。正向跳变处切开并保留间隔。已有批次沿用冻结计划，新的连续批次按[停顿检测](../../backend/src/finintel/recording/speech.py)选取切点。停顿切点距两端和其他切点至少 3 秒，每批最多 7 段。无可靠停顿时保留整批。尾批、缺口和跳变可产生更短分片。
2. 每片封存独立 WAV，登记媒体、任务与保留依赖。Worker 经服务准入和费用预留调用 ASR，保存不可变原稿与真实分片锚点。符合条件的空识别只在同一任务内对同一片做一次增益恢复，分别留存请求证据，合并结算（ADR-246、ADR-276）。相邻文字上下文、跨片分句和合并结算均不合并音频。
3. **ASR 短碎片合并保留规划，尚未启用**。候选方案仅在新批次首次封存前减少同一连续范围内的过密切点，保留全部采样、真实缺口、录制边界和已冻结计划。先用封存样本比较切点和时间映射，再经授权验证识别及下游校对、分段、回放、时延与总费用。验证通过后由系统自动处理新音频，不重切历史分片。若升级切分计划版本，补投和回放须同时兼容旧版本。

ASR 可跨分片并行（候选全局 8/每会话 2，实际以配额、延迟测试决定）。分片有 content/session/run/seq、start_ms/end_ms、sample_count、hash、state、attempt、版本。幂等键包含实际音频输入、预处理版本、供应商/模型配置，用户主动重跑使用新代次。成功结果复用，未知请求结果或计费先对账。保存 request_id、原始 text、duration、usage 记录。429/503 退避，格式错误改由合法预处理或人工处置。504/网络超时可能已计费，标记不确定。原始稿不可覆盖，时间精度 `SEGMENT`，不造逐字时间戳。未识别分片与静音或空文本分开标记。

[ADR-151](../adr/ADR-151.md) 记录 M1-03 的指定场次试用。长期模式按 [ADR-179](../adr/ADR-179.md) 核对授权账号、房间和场次，使用服务管理中心已发布并加载的配置。试用授权和真实评测仍须单独确认。滚动清单和尾片来自当前录制的可信封存范围，音频包边界不明确时保留源文件。

允许乱序返回，UI 可以展示已完成分片并标记缺口。增量时间轴单会话串行写入并按时间排序。关场按 [任务契约](task-runtime.md) 核对尾片、音频登记和文字任务终态，报告保留实际覆盖和缺失范围。延迟分别记录封片、ASR、校对、时间轴、端到端，30–90 秒是正常负载目标，不含完整核验。容量评估须分别统计解码批次、识别分片、实际供应商请求与耗时，按实测限频调节并发。遇预算等待时保留所需媒体，录制独立继续。

## 7. 动态、作品及手动链接

首次启用新监控目标建立基线（记录首次扫描的发布 ID 与时间/游标），不下载全部历史；基线期间新增通过扫描回看补获，不依靠单一发布时间作为唯一游标。后续轮询采用分页、重叠回看、ID 幂等与有限扫描；游标仅在本批发现记录/后续任务原子持久后推进，失败不推进。置顶、补发、更新、删除单独处理；原始内容不可访问不自动删除已保存文字。支持手动时间区间/最近 N 条回溯（预览、上限、预算提示）；与自动监控共享唯一键 `(platform, publication_id)`（若平台 ID 命名空间按类型则加入 kind）。原始正文版本不可覆盖，正文/图片/媒体发生实质更新时生成新输入版本。

B站多 P 视频按 `docs/architecture/bilibili-video-parts.md` 实施：一个 BV 是发布容器，
每个 P 以稳定 `cid` 建模为独立内容单元，`part_no` 只作可变化的展示顺序。已知 BV 必须
由详情复查产生新的不可变分 P 清单并与旧清单比较，才能发现原视频后续新增 P；失败或
结构异常不改变旧清单。同一 BV 不自动证明内容连续，跨 P 或跨 BV 的连续系列只能形成
带原文证据的候选并由用户确认；各 P 分别转写和建立本地时间轴，不拼接虚假连续全局时间。

抖音跨视频连续性按 `docs/architecture/douyin-video-series.md` 实施：一个抖音视频 ID
始终是独立发布和内容单元，不虚构多 P。不同视频 ID 之间只建立同一博主、有原文证据的
语义系列候选；授权首方合集字段须经验证后才可作为线索，标题/话题/相邻发布时间仅用于
召回。新视频可追加、补齐、桥接或改序，但不得自动覆盖用户确认的关系；重复、切片和独立
更新先分开判断。引用保留视频 ID 与视频内本地时间，媒体不可用不删除关系与文字证据。

手动链接导入：只接受支持的平台规范 HTTPS 直链，包括内容、直播或用户页类型；用户页可
引导添加监控。不支持 `b23.tv`、`v.douyin.com` 等分享短链，短链须在 DNS、HTTP、
浏览器导航或媒体请求前明确拒绝。规范直链仍校验域名、协议、目标、非允许端口、文件 URI
和后续实际连接 IP，防止 SSRF/DNS rebinding。下载支持许可范围内的 Range 续传
（ETag/版本一致且服务支持），否则重下；文件大小/并发/内容类型/解码安全检查；失败
持久化，已保存原文可部分分析。图文保存原始顺序和图片字节；文章提取结构化段落、标题、
内嵌图片和原文链接，禁止不受信任 HTML 直接渲染。B站旧 `/read/cv/*` 若继续兼容导入，
在 Adapter 边界归一为图文并保留旧文章 ID。定位使用 paragraph_id/image_id，不使用虚构
时间戳。转发保留转发文字及源关联，仅在授权可读时处理原文。优先复用现有
publication/content，重复导入不得自动重跑付费分析。

## 8. 跨平台去重与阶段复用

两层模型：Content 为逻辑作品；ContentPublication 为每个平台发布记录，保留标题、发布时间、封面、文案、URL、原始版本；ContentRelation 表示剪辑、改编、直播片段、疑似重复等。跨博主不自动归并作品或观点；文件字节可独立内容寻址去重。对同博主先按平台 ID 精确查重；再根据媒体类型/时长/近似标题/发布时间等召回候选（候选窗口可配置且全历史 exact hash 不受窗口限制），不能凭标题、相近主题直接归并。优先本地免费指纹，再必要时调用已批准的付费阶段。

| 内容类型 | 首选本地证据 | 进一步判定 |
|---|---|---|
| 视频 | SHA-256、ffprobe、音频标准化 hash/Chromaprint 候选 | 多窗口音频匹配、采样帧 pHash、覆盖度、时间映射、正文/字幕/新增画面检查 |
| 图文 | 图片 SHA-256、顺序/数量、正文规范 hash | pHash 多图匹配、图像局部差异、必要 OCR 辅助 |
| 文章 | 规范化正文 SHA-256、段落结构、内嵌图 | n-gram/SimHash 候选、段落 diff、数字/否定词等差异 |

规范化仅去无意义格式差异，保留数字、符号、否定、图片顺序与正文；原始文本独立留存。Chromaprint 为近似音频指纹候选，不保证对短剪辑、口播或背景音乐可靠；不将相似度当概率，不提前锁阈值。保留算法/版本、特征摘要、候选、匹配覆盖、差异、判定规则和审核历史，媒体清理后保留合法必要指纹。自动合并仅在同博主、所有实质内容等价得到可靠确认时；早期以 exact hash + 正文/视觉/附件一致为高置信自动路径；近似编码/剪辑使用人工审核直到标注集支持阈值。一个媒体 hash 相同但平台文案不同的发布记录可归于共享核心作品仅当差异为非实质发布元数据；含新增观点、数据、关键图像则独立版本/作品并关联。疑似重复不影响原始来源保留；可先复用确切相同的阶段输入，无法判断时不跳过付费任务，或设有界审核等待后继续独立处理。

阶段复用与作品判定分开：媒体字节相同可共享 blob；ASR 仅音频输入等价且时间映射可信时复用（音频近似候选不等于输入等价）；OCR 仅同图或经过确认可兼容的图；校对还需同博主词库、上下文、提示词版本等兼容；总结需全部输入、时间口径、提示词及模型配置兼容；核验需陈述、数据时点和证据新鲜度兼容，旧证据不可无条件复用。音频相同而新增画面时可复用 ASR，仍分析视觉差异。直播切片默认关联不合并，可靠时间映射才复用片段。指纹算法失败不影响独立采集。

并发：同博主的候选归并事务锁（短事务）+ 重新检查候选/唯一索引 + stage idempotency + lease；计算指纹及外部请求在事务外。先落临时 publication/content，再归并至 canonical id；保留 alias、原始 artifact version、引用映射及审计；合并/拆分可逆且重建索引、日报统计、观点/情报聚合。若付费任务已经发出，不宣称撤销费用；结束后判断结果能否复用。若曾清理媒体而缺少可靠比较证据，保守独立或人工审核。第二平台晚发布同一作品只增加 publication，不将旧观点计入新发表；独有新增内容照常分析。

## 9. 媒体存储、保留与清理

```text
data/media/
  live/<session_id>/<recording_run_id>/
    video/
    spool/
  live-audio/<session_id>/<recording_run_id>/<segment_id>/
  video/<content_id>/<artifact_id>/
  audio/<content_id>/<segment_id>/
  images/<blob_id>/
  derived/<artifact_id>/
  temp/<task_run_id>/
```

路径为逻辑建议，最终采用生成 ID、相对路径与受控根目录。DB 保存 artifact/blob 引用、size/hash、mime/codec、created_at/finalized_at、retention class、expires_at、状态、pin、依赖/租约；禁止仅根据文件名或 mtime 批量删除。音视频默认从采集完成起 7 天（直播整场封存后起算，派生音视频不通过重新生成无限续期）；图片及文字长期保留；6 秒 TS Spool 是受容量/高水位/最老年龄约束的中间数据；直播录制期间及关场保护期保留，关场后的专项回收按下文 ADR-134 门禁执行，不得以 7 天保留规则无限积累。临时 ASR 分片建议成功处理且无依赖后 24 小时清理。未完成 ASR、预算等待、正在读写/导出、用户锁定及其他必要媒体依赖豁免，已终止任务显式释放依赖。核验任务仅依赖文字时不阻塞媒体清理。共享 blob 需所有引用均可释放才删除，独立逻辑媒体状态与物理存储状态区分。媒体删除不删除逐字稿、报告、指纹及证据定位；失效链接保留来源与状态。手动清理预览可释放空间、受影响内容及依赖，禁止删除 active write，用户明确放弃后释放等待任务，记录审计。不可保证历史媒体能重新下载。

直播存储专项（[ADR-134](../adr/ADR-134.md)，M1-05）：原始输入（FLV/其他已支持协议及分卷）、约 60 秒 MKV、约 6 秒 TS 在录制期间均保留。关场且全部运行结束、封存预约/恢复完成后，优先回收已核验、可重建且转写/播放/其它依赖已释放的 TS；原始输入须额外证明全量音视频及真实时间轴已由正式录像可靠覆盖、恢复所需证据持久保存后才可提前释放。未核验、失败、缺少原始证据或存在任何保护的文件保持现有保留规则。MKV 继续按默认 7 天及保护例外保留，历史回放使用正式归档及受控派生资源。清理责任与状态须持久化，清单、原始摘要、真实缺口、引用与审计永久保留；清理不得修改源证据或宣称不存在真实缺口。M1-05 先实现直播专项，M2-04 承接跨内容完整生命周期与磁盘压力验收。

清理流程：事务锁定候选、检查引用/租约并标记 DELETING → 删除或移动到受控临时区 → 事务标记 DELETED/MISSING 与事件；失败重试；所有 reader/writer 先获得租约并检查状态，过期租约按实际进程对账，避免读删竞态。容器重启恢复未完成清理，处理 DB/磁盘不一致。不要对正常未处理内容做静默紧急删除。

磁盘保护候选：80% 使用告警、90% 停新下载及新录制，同时检查绝对剩余空间（候选 10 GiB 告警、5 GiB 暂停新任务，任一阈值触发）；95% 或低于 2 GiB 时受控封存并暂停现有录制以保护 DB 和文件系统；以实际独立卷、剩余空间与增长速度调整，恢复使用滞回（如低于 85% 且剩余 >10 GiB），需实测。数据库/备份空间独立监测。预算积压可超 7 天，必须显式显示积压字节、预计可用时间、暂停原因。自动清理只清理合法到期且无依赖的文件，磁盘恢复后重新检查直播状态。录制空间估算 GB=博主数×每日小时×总码率 Mbps×3600/8000；2 位×4h×8 Mbps = 28.8 GB/天、201.6 GB/7天（仅录像），200 GB 盘不足，建议按实际视频、备份和预留扩容。该情景仅示例，不是用户确认硬件配置。

## 10. 可观测性及验收

指标：监控成功率/最后成功时间、开播发现延迟、FFmpeg 心跳/吞吐、实际录制时长与 gap、封片延迟、TS Spool 字节/最老年龄/高水位触发、Audio Worker 心跳/积压/恢复延迟、ASR backlog/RTF/P95、付费请求数/未知账单、去重候选/确认/复用率、孤儿文件、磁盘空间/保留豁免、清理失败、授权状态。日志 trace_id/session_id/content_id/task_run_id，敏感字段统一脱敏。SSE 事件使用已确认架构的 durable event；不传凭证及原始敏感 URL。

| POC / 测试 | 验收条件与当前证据范围 |
|---|---|
| CAP-01 双平台授权 | 用户扫码、重启恢复、过期与撤销正确处理；无凭证泄漏；逐项填写能力矩阵 |
| CAP-02 直播状态 | 正常条件 P95 开播发现 ≤60秒；网络/授权异常不误判下播；新会话不与旧会话合并 |
| CAP-03 录制并发 | PASS（POC-01 本地合成 5 路）；真实平台 5 路仍由授权平台验证 |
| CAP-04 崩溃恢复 | PASS（POC-01 合成媒体/linux-arm64 容器）；真实平台协议与 AMD64 仍待验证 |
| CAP-05 ASR | PCM 格式/时长/大小正确，尾片/乱序/迟到/超时/预算等待正确；正常负载端到端目标30–90秒 |
| CAP-06 播放 | PASS（POC-01 派生 MP4/Range/Chrome seek）；断流后正式映射与清理后文字引用仍随 M1 验证 |
| CAP-07 作品监控 | 初次无自动历史下载、分页/置顶/新旧混合/失败游标/多P/重复导入无丢失或重复；正常动态发现 P95 ≤10分钟 |
| CAP-08 去重 | 标注集覆盖完全相同、重编码、增字幕/画面/数字、剪辑、不同主题、背景音乐、多图顺序；自动路径不得在该测试集误合并；报告精确率/召回率，阈值待评审 |
| CAP-09 并发去重 | 同一作品并发发现、合并/拆分、输入版本差异、旧引用有效；已确认等价任务无重复投递付费调用（外部未知结果单独处理） |
| CAP-10 清理 | 7天到期、预算积压、共享引用、读写竞态、磁盘高压及重启；保留受保护媒体及文字 |
| CAP-11 安全 | 规范直链校验、恶意文件名/媒体、凭证日志、浏览器会话隔离、授权撤销、DNS 固定、访问范围；不支持短链 |
| CAP-12 长跑 | 至少72小时运行测试，按环境记录断流、错误、延迟、空间/CPU/RAM；模拟测试不得替代真实平台能力测试 |

POC-01 仅在合成媒体与 linux/arm64 容器范围通过；真实平台协议兼容由 POC-03 验证，linux/amd64、磁盘写满、Spool 容量/长期背压和 72 小时由 M2-04/M5-03/M5-04 验证。这些后续门禁不能因 POC-01 通过而省略。

前一轮 POC 保留：Procrastinate 队列的事务/outbox、锁、重试、进程 kill、持久调度及优先级隔离；若不达标评审 Celery+Redis。Embedding 测试中文证券代码/数字/术语混合检索及 BGE-small-zh-v1.5 CPU 延迟、召回、内存及模型替代；后续确定量化评测。平台能力 POC 是真实采集前置门槛；未授权或不支持必须阻断对应功能，不能模拟成功。

## 11. 已确认决策及后续门槛

| ID | 已确认方向 / 后续验证 |
|---|---|
| ARCH-15 | 平台能力矩阵 + 统一 Adapter DTO/错误模型，官方授权优先 |
| ARCH-16 | 按需隔离 Chromium 扫码，短时会话，加密 storage state，凭证与目标独立 |
| ARCH-17 | 直播30秒/作品5分钟轮询建议，错峰、限频、退避、游标补偿 |
| ARCH-18 | 平台/会话/录制/AI 状态分离，120秒明确下播、5分钟候选恢复窗口 |
| ARCH-19 | 独立 RecorderSupervisor、唯一录制 lease/fencing、分段封存与重启恢复 |
| ARCH-20 | 原始分段 MKV 候选、60秒目标、stream copy 优先、兼容 HLS 派生 |
| ARCH-21 | ADR-013 单路上游、6 秒有界 TS Spool、独立 Audio Worker、约 30 秒解码窗口、非流式 ASR。实际分片见第 6 节 |
| ARCH-22 | PTS/采样数/run 映射、gap 与分片级时间戳、按序聚合与迟到修订 |
| ARCH-23 | 增量分页及历史回溯、平台 ID 幂等、多 P、链接导入安全 |
| ARCH-24 | 分层本地指纹、候选审核；未评测近似阈值不自动合并 |
| ARCH-25 | 分阶段分析复用、并发归并、可逆关联、旧版本引用及索引刷新 |
| ARCH-26 | 音视频7天从采集完成起、依赖/共享引用保护、临时分片24h候选 |
| ARCH-27 | 磁盘阈值/绝对空间/滞回、受控暂停与自动恢复，默认值待 POC |
| ARCH-28 | 平台、录制、ASR、去重、清理和安全 POC/验收门槛 |

## 12. 官方参考资料与限制

- B站开放平台：https://open.bilibili.com/doc/ ；直播开放平台：https://open-live.bilibili.com/
- 抖音直播 SDK：https://developer.open-douyin.com/docs/resource/zh-CN/dop/ability/douyin-live-sdk/douyin-live-sdk/ ；平台能力规范：https://developer.open-douyin.com/docs/resource/zh-CN/interaction/operation/rules/abilities
- Playwright auth：https://playwright.dev/python/docs/auth
- FFmpeg formats（分片边界及关键帧）：https://ffmpeg.org/ffmpeg-formats.html
- DeepSeek ASR：https://api-docs.deepseek.com/zh-cn/guides/asr/
- Chromaprint：https://github.com/acoustid/chromaprint

POC-01 的历史验证仅覆盖本地合成媒体及 linux/arm64 容器，未执行真实平台登录、采集或真实 ASR。实际平台账号授权、真实流协议与编码、API 配额、linux/amd64、磁盘写满、Spool 长期背压、模型准确率或 72 小时性能须分别查阅[进度与验收证据](../development/progress.yaml)。本文 DTO 与路径为内部契约草案，正式接口及数据库结构以对应版本化契约为准。

## V0.3 参考实现补充
三个用户指定仓库及许可证检查见 `capture-references.md`。不改变已确认的适配器、授权、录制及去重规则。

## 视频与直播关键帧证据（ADR-056）

- **来源与隔离**。从本地授权视频或同一录制源已封存的录像段异步解码。独立限制解码并发和积压，不新增上游连接，不占用录制写入或低延迟音频通道。负载过高时推迟视觉任务并登记缺口。
- **选帧**。场景切换、局部数字或画线变化、文字变化、周期兜底和语音指代回溯共同产生候选。过滤人物动作、浮层和动画噪声时保留内容区变化。编码关键帧仅用于解码定位。相似度仅筛选候选，复用前检查局部差异、输入与配置等价性。频率、窗口及阈值由 [POC-08](../development/poc/POC-08/plan.md) 验证。
- **定位**。保存内容单元或场次、录制 run、源段、真实 PTS 与时基、映射精度、图片哈希和区域。相同图片允许共享存储，每次出现独立定位。时间重置或断流后重新校验映射，禁止跨缺口推断连续展示时长。
- **任务与保留**。通过业务 Task、Outbox 和 fence 处理重投及迟到写入。待抽帧、补帧或重试所需源段先建立依赖保护，预算等待保留输入，未知费用先对账。有效帧指承载独立内容、被引用或用于复核冲突的画面，按永久图片固化。确认图片可读、映射与引用持久化且无待处理依赖后才释放对应保护。临时候选按依赖清理，音视频默认七天并遵守 ADR-055。原录像清理后仅禁用不可用的播放入口。
