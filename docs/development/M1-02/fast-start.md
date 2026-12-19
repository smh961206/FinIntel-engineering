# 抖音真实开播后的快速确认与取流

2026-12-19。范围是 M1-02 从用户实际开播到首份媒体的等待。设计见 [ADR-120](../../adr/ADR-120.md)。

## 延迟复盘

- 22:57:15 最近一次成功检查为 OFFLINE，下一轮安排在 22:57:45。
- 22:57:45 的检查开始后，日志出现直接 reflow `business` 重试和回退；22:58:01 身份页 `no_response` 重试；22:58:19 才完成确认并写入新场 `38bfb067`。
- 发现写入后创建录制运行只用 0.52 秒，且最终连续封存 306,296 毫秒，但真实开播到检测之间的最多30秒轮询与34秒确认链没有被这段指标覆盖。
- 参考 DouyinLiveRecorder 的目标是拿到可播放直播数据后直接持续录制；不能沿用其固定凭证或绕过平台验证，但应移除已绑定账号不必要的 reflow/身份页等待。

## 修复

- 抖音监控周期改为5秒，错误退避以5秒为基数；429 冷却、本人验证、PAUSED 和共享限流保持。
- 数字 UID 已确认 LIVE 且账号长期 `web_rid` 已 VERIFIED 时，直接调用固定官方 `web/enter`，在同一次响应中完成主播、当次房间、长期房间、访问限制和 AVC 候选核验。
- 成功响应只在内存中交接给同场自动录制；录制侧重新执行全部当前守卫，不再调用第二次 reflow/enter。失败仍回退原 reflow。

## 验证

| 项目 | 结果 |
| --- | --- |
| 后端非集成全量 | 792 项通过 |
| 完整临时 PG17 | 130 项通过 |
| 快速 enter 监控单测 | 已核验账号不等待 reflow，Observation 含正确主播、场次、绑定、标题及内存响应 |
| enter 响应交接集成 | 不再次调用 reflow 或 enter，直接通过媒体门禁并封存 |
| Ruff、格式、mypy | 四个变更源文件通过 |

回退只恢复上一版 Collector；无迁移，原运行、媒体和审计保留。下一场真实开播需记录用户实际开播时间、5秒周期检查、建场、运行和首份媒体时间；5秒轮询仍是上限，不是零延迟保证。

## 发布核对

- 发布目录 `data/releases/faststart120-th9v0c_u`，以 capture119 Collector 为基线仅替换 `collection/rooms.py`、`collection/live_poll.py`、`recording/automatic.py`、`recording/bili_trial.py`。
- 部署前只读门禁为 `protected_nonexempt=0`、`exempt=0`、`total=0`。只重建 Collector，实例 `369690dde1ac` 更新为 `ff8046088b69`，健康且重启次数 0；API、DB、Worker、Scheduler、Web、授权出口均未重建，七个服务健康。
- 容器内四个文件摘要与提交一致，无迁移。上一场已关闭且无有效租约；申明辉抖音监控保持开启并处于 OFFLINE。真实开播时刻到首份媒体的收益仍待下一场实测。

## 2026-12-19 23:14 真实开播复测

- 5 秒监控周期生效，23:14:05 的周期进入确认；本次快速 `enter` 未命中后回退 reflow，23:14:08.621 建场，23:14:08.652 创建运行，确认链约 3 秒，未再出现上一版的 34 秒身份阻塞。
- 快速 enter 直接成功分支仍未在自然场命中，因此本项继续保留 `in_progress`。
- 同一运行在开播后真实发生一次上游换线并成功续接，记录 238 毫秒跨度；自然结束附近暴露的另一时间边界由 ADR-121 修复并从已关闭 TS 恢复，最终 4 片归档通过。

### 仍未完成：enter 未命中原因与同轮复验

23:14:05 进入检查后，日志只有“直播监控 enter 快速确认未命中，回退 reflow”，没有具体原因。直连 reflow 随后在 23:14:05.895 返回业务拒绝，回退路径到 23:14:08.161 仍未完成；最终 23:14:08.621 建场、23:14:08.652 创建唯一运行。3 秒确认仍会漏掉已经开播的内容，不能以 `detected_at` 后启动快掩盖。

核对实现后发现旧代码只尝试一次 enter，且捕获 `OSError` 时没有区分异常类型；`Limited` 与 `VerificationStopped` 也都继承 `OSError`，若直接套用短重试会把 429 或本人验证错误降级成普通未命中，再回退另一个平台请求。

ADR-122 的实现边界：

- 已由数字 UID 状态确认同一 LIVE 场次后，快速 enter 对固定瞬时可恢复分类在当前检查内最多请求三次，重试前分别等待 0.25 秒、0.5 秒；耗尽仍走原 reflow。复验仍经当前租约、凭据和目标守卫，不改变下一次 5 秒轮询计划。
- `PreflightBlocked` 只在 `ENTER_RECOVERABLE` 内重试；`EnterUnavailable` 只在属于已批准瞬时分类时重试。`ROOM_UNAVAILABLE`、`ENTER_STREAM_MISSING`、`FLV_UNAVAILABLE`、`ENTER_HEVC_ONLY`、主播/房间/绑定冲突、访问限制、拒绝、无效格式与不匹配均只尝试一次。任意原始 `OSError`、`ValueError` 不重试。
- `Limited`、`VerificationStopped` 在 enter 捕获层原样上抛到 `poll` 的统一限流冷却与本人验证暂停，不短睡重试、不回退 reflow。`SessionBlocked` 沿原路径传播。
- 瞬时未命中记录固定 reason 和重试序号；最终未命中记录固定 reason 再回退。任意 `OSError` 只输出类型名，`ValueError` 输出 `INVALID_RESPONSE`，地址、令牌、异常正文和响应内容都不进入日志。

| 验证项 | 实际结果 |
| --- | --- |
| 定向快速 enter 场景 | 12 项通过；覆盖第三次成功、两次重试耗尽、永久分类不重试、日志脱敏、429 与本人验证上抛 |
| 自动录制单测文件 | `test_auto_capture.py` 113 项通过 |
| 后端非集成全量 | 813 项全部通过：沙箱内全量 812 项通过，唯一临时 Unix 套接字权限用例在受控环境单独复跑通过 |
| 临时 PG17 集成 | `bash scripts/test_m1_pipeline.sh` 130 项通过，退出 0 |
| 静态检查 | 两个变更文件的 Ruff 格式、Ruff 检查及 `live_poll.py` mypy 通过 |

代码提交 `3afa873`。该修复减少的是 enter 的状态传播收敛等待；它没有消除平台通知、轮询周期或上游首帧本身的延迟，也不能保证每次 enter 都能成功。

### ADR-122 发布核对

- 发布目录 `data/releases/fastenter122-voYtMB`。以 `tailrecover121-j1koklz4/collector-src` 为基线，只替换 `finintel/collection/live_poll.py`；导入检查及 Compose `config -q` 通过。
- 提交、发布文件与容器内文件 SHA-256 均为 `bad117560228164a8a15c0518e163800276f23d1e1e74784a47589b84ffcb69f`。
- 部署前后只读门禁均为 `protected_nonexempt=0`、`exempt=0`、`total=0`。仅重建 Collector，实例 `dcae93966116` 更新为 `1abee426e8de`，健康且重启次数 0；API、DB、Worker、Scheduler、Web、授权出口实例均未变，七个常驻服务健康，无迁移。
- 发布后监控成功轮询：申明辉抖音游标为 `OFFLINE / OFFLINE`，`last_success_at=2026-12-19 15:50:21.238128+00`，`next_poll_at=15:50:26.238128+00`。监控保持开启，下一次自然开播直接进入新版本。
- 真实直播中 enter 瞬时未命中后同轮成功、实际开播到首份媒体的收益，以及真实平台 429/本人验证暂停仍需后续自然场核对。本项当前为 `mock_only`，不能据离线和临时 PG17 结果宣称真实成功收益已验收。

## 2026-12-20 00:52 复测：ADR-122 未达目标

用户确认开播后，只读观测到：

| 北京时间 | 实际事实 |
| --- | --- |
| 23:51:15.645 | 成功保存的抖音数字 UID 状态仍为 OFFLINE。 |
| 23:52:22.003 | 最近保存仍为 OFFLINE；下一轮计划在 23:52:27.003。 |
| 23:52:28.289 | 数字状态 LIVE 后第一次 enter 返回 `ENTER_NOT_LIVE`，ADR-122 记录 retry=1。 |
| 23:52:28.894 | 第二次 enter 仍为 `ENTER_NOT_LIVE`。 |
| 23:52:29.780 | 第三次仍失败，才回退 reflow；两次串行复验使回退起点比首次未命中晚约 1.49 秒。 |
| 23:52:30.002 | 直连 reflow 业务拒绝并进入 ADR-112 的两秒等待。 |
| 23:52:32.181 | 直连 reflow 再次业务拒绝，回退官方授权页。 |
| 23:52:32.753 | 官方授权页响应完成核验，建立场次 `30d613c1-23d8-42c9-88bd-096319da3961`。 |
| 23:52:32.789 | 创建唯一录制运行，首份媒体尝试成功。 |

数字 UID 状态在检查中读到 LIVE 不晚于 28.289；32.753 是确认链完成并建场的时刻，不是状态首次 LIVE 的时刻。用户实际开播早于首次只读检查，因此开头确实未录到，不能以建场后 36 毫秒开录掩盖。

直播开始后的录制本身正常：23:56:10.748 运行因 `STREAM_ENDED` 停止，单运行、单 FFmpeg、无换线、无错误；最终 4 个 MKV、36 个 TS、215,986 毫秒，归档验收退出 0，回放索引四段连续且能从开头播放、定位到结尾。

下播后还发现界面问题：运行已停止封存，场次仍等待平台确认，WebUI 却显示“直播中但未录制，媒体流已结束”和“直播中 · 已停止”。原因是 `notify_session` 对已打开场次的状态变化只递增版本、不发事件，页面保留了旧 `ACTIVE/LIVE` 与新的 `STOPPED/STREAM_ENDED`。23:58:17.945 正式 CLOSED 后才显示“已结束”和 00:03:35。

## ADR-124 修复与验证

- 已核验长期 `web_rid` 的抖音账号在每次检查直接请求固定官方 `web/enter`，即使数字 UID 状态仍为 OFFLINE。新增 `douyin_enter_live` 从唯一房间读取当次房间号，执行与录制相同的 `douyin_flvs` 全门禁；通过后直接返回内存 LIVE 观测并建场，不等待 UID 状态或授权页 reflow。
- 数字状态 LIVE 而 enter 未通过时只请求一次，记录固定 reason 后立即回退 reflow；`Limited`、`VerificationStopped` 仍原样交统一冷却/暂停，不回退。普通 OFFLINE 探测的 `ENTER_NOT_LIVE` 不持续刷告警。
- 移除直连 reflow 的两秒等待和第二次请求：固定业务拒绝立即可由同一租约回退官方授权页。该变化取代 ADR-112 的决策一；ADR-122 同轮串行复验整项由 ADR-124 取代。
- 已打开场次的平台状态变化也提交 `live.recording.updated`，使页面立即可重读 `SUSPECT_END/OFFLINE`。前端另有防御投影：已录到媒体后 `STOPPED / STREAM_ENDED / 无重试` 即使暂时仍见 `ACTIVE/LIVE`，顶部显示“等待下播确认 · 已停止”，不再报“直播中但未录制”。

| 验证项 | 实际结果 |
| --- | --- |
| 合并最新主线后的后端非集成全量 | 839 项全部通过：沙箱内 838 项通过，唯一临时 Unix 套接字权限用例在受控环境单跑通过 |
| 自动录制与直连定向 | `test_auto_capture.py` 与 `test_douyin_direct.py` 159 项通过 |
| 临时 PG17 主集成 | `scripts/test_m1_pipeline.sh` 131 项通过，退出 0 |
| 授权采集定向集成 | `test_collector_credentials.py` 12 项通过，含“UID 状态 OFFLINE、官方 enter 通过门禁并独立建场、响应仅存内存”的真实临时库场景；外围脚本在测试通过后的既有超级用户授权检查处退出 1，不记为整脚本通过 |
| Web 全量 | 20 个文件 282 项通过；新增已录媒体后流结束显示“等待下播确认 · 已停止”且无告警的用例 |
| 静态与构建 | 后端变更文件 Ruff、格式及四个源文件 mypy 通过；TypeScript、定向 ESLint/Prettier、生产构建通过 |

## ADR-124 发布核对

- 代码提交 `90ef793`，基于已部署 `handoff124-ECSRd2` 构建发布目录 `data/releases/startroom124-B2mw2Y`。相对当前线上 Collector 只替换 `auth/douyin_direct.py`、`collection/live_poll.py`、`collection/live_sessions.py`、`recording/douyin.py`，导入、逐文件摘要和 Compose 配置检查通过。
- 部署前及最终只读门禁均为 `protected_nonexempt=0`、`exempt=0`、`total=0`。只重建 Collector：`1f8679bdc479 → 66263d36b9a0`，健康且重启次数 0；其余六个容器实例未变，七个常驻服务健康。无迁移、无公开 API/DTO 变更。
- Web 新资源复制到现有挂载目录后原子替换入口，旧哈希资源保留。8080 实际入口 SHA-256 `201737bf3965…`，新 `SessionInfo-PanVP1DD.js` SHA-256 `26d522ea6600…`，HTTP 200，容器内文件与发布目录一致。
- 发布后 B 站新 Collector 于 07:31:47.660 成功轮询，下一轮 07:31:52.660，周期 5 秒、OFFLINE/OFFLINE。申明辉抖音监控在部署前已由用户关闭，`live_enabled=false`，游标保留用户关闭前状态；本轮未擅自启用，因此 UID 仍 OFFLINE 时官方 enter 独立发现、同次立即回退与下播即时投影的真实收益尚待用户开启后的下一场自然直播验证。
- 维持结论：`fast_enter_discovery_124` 为 `mock_only`，M1-02 为 `in_progress`。新修复消除了本次已证实的串行浪费并提供独立官方房间信号，但不能保证平台尚未向任何允许接口公布的内容零延迟可得。

## 诊断增量与真实复测准备

- 用户要求继续直到处理完成后，通过现有业务切换把申明辉直播监控启用为抖音；单平台约束下 B 站直播监控关闭，并留有 `creator.live_platform` 审计。抖音监控 07:37:47.701 完成首轮成功轮询，随后保持 5 秒周期、`OFFLINE / OFFLINE`。
- 提交 `57dac49`：数字状态仍 OFFLINE/UNKNOWN 而官方 enter 独立通过时，记录固定日志“直播监控 enter 独立发现 LIVE 数字状态=OFFLINE/UNKNOWN”；离线探测失败只在 reason 变化时记录一次，避免每 5 秒刷日志。`test_auto_capture.py` 139 项和后端非集成全量 839 项通过。
- 诊断增量发布目录 `data/releases/startlog125-0tNbCQ`，只在 `startroom124-B2mw2Y` Collector 上替换 `collection/live_poll.py`，文件 SHA-256 `f03563635225…`。门禁 protected_nonexempt/exempt/total 均为 0，只重建 Collector 为 `21590d908e8a`，健康且重启 0，其余六个实例未变。
- 发布后真实离线检查记录一次 `直播监控 enter 离线探测未确认 reason=ENTER_NOT_LIVE`，后续同因未重复；07:39:48.388 抖音实际成功轮询，下一轮 07:39:53.388。下一场自然开播将据固定日志直接判断是否是数字状态仍 OFFLINE 时由官方 enter 独立发现。
