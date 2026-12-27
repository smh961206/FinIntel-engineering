# M1-02 直播主流程验收复核

2026-12-27，按[任务表](../backlog.yaml)的 24 个 ID 复核。结论为 `in_progress`。保留 [12 月 19 日快照](completion-audit.md)，后续以[产品场景](../../product/PRD.md)、[监控节奏](../../adr/ADR-123.md)、[跨轨边界](../../adr/ADR-306.md)和[恢复要求](../../adr/ADR-311.md)为准。五路、72 小时、业务卷容量及真实中断接管仍需各自证据。

## 12 月 27 日部署规则修订

按 [ADR-104](../../adr/ADR-104.md) 和[逐服务检查](../../architecture/deployment.md#逐服务检查)，所有账号均保护录制器。下文早先的账号豁免和全局等待只反映当时的操作。独立更新其他服务不再等待下播。保留原有四类对象只读查询，去除房间和绑定匹配，无新增依赖。

- 旧规则下，申明辉两平台各四类对象单独出现均误放行。修订后运行 `PYTHONPATH=backend/src:scripts backend/.venv/bin/python -m pytest -q scripts/test_live_recovery_check.py scripts/test_check_closed_flv.py scripts/test_live_samples.py`，84 项通过，退出 0。模拟有直播时独立服务通过，录制器及间接打断路径返回 2，关联信息缺失返回 3。空闲时可通过。
- 北京时间 13:37:42 至 13:37:43，使用 `scripts/check_live_recovery.py` 逐次只读检查本机 `finintel-demo`。分别指定 `--service collector`、`api`、`web`、`worker` 和 `--service api --affects-collector`，均无保护对象并退出 0。13:37:50 另查李大霄抖音会话已在 13:35:52 关闭，录制已停止。没有切换服务或验证真实在播期间的发布。以上检查不替代下次部署前的复查。

## 本机只读观察

- 北京时间 10:28:27，以只读事务、500ms 锁等待和 3 秒语句时限，按账号关联场次并统计非空场次 ID。B 站 26 场，抖音 53 场，均有结束时间。从 12 月 26 日 23:17 的[恢复复验](live-recovery-311.md)至快照时两平台新增场次均为 0。启用直播监控且有游标的 B 站 1 个、抖音 2 个，均为 OFFLINE。历史场数不能证明连续录制成功。未读取凭据、媒体或发起平台探测。
- `backend/.venv/bin/python scripts/check_live_consistency.py --revision HEAD` 比对当时的 `7cef1b21`，返回 1。Collector 所查 5 项和 Scheduler 2 项匹配。另用同一只读摘要方法核对 Collector 的 live_poll、lease、retry、reconcile、automatic 和 platform_sessions，均与 `e0942ebc` 一致。这里比对的是本次改动前的发布基线。
- API 的 recording/dispatch、recording/recovery、transcription/real_correction 与 `017f7103` 匹配，与 `e0942ebc` 不同。主 Worker 和两个批处理 Worker 的 ai/prompt_review 与仓库版本不同。仅据摘要不能判断执行错误。下次发布按各服务实际挂载确认差异来源，勿整栈替换。未将这四个服务记为版本一致。

## 逐项证据与缺口

下表的“本轮回归”均为离线测试。历史证据包括[双平台自动录制与容量](acceptance.md)、[抖音自然场](douyin-live-20261220-2113.md)、[B 站自然场](bili-live-20261220-2048.md)、[监控恢复](monitor-recovery-149-150.md)、[前缀恢复和回放](live-recovery-311.md)及 [Web 验证](../R1.md)。

| ID | 可核对的证据 | 继续验收 |
|---|---|---|
| AT-001 | 旧版两平台有实播，临时库有自动录制。12 月 27 日在用版本新增两路抖音并发收件 | 新版各连续两场，含同博主双平台隔离、重复 LIVE、手停、封存和恢复 |
| AT-002 | 旧版合成五路有实际重叠、内存及封存统计 | 五场业务并发，逐场核验可看、互不阻塞 |
| AT-003 | 旧场有 7 片视频按轨恢复，临时库覆盖续租与恢复。10:54 抖音场在首轮内自然重连并继续登记音频。[双平台收件计时修复](flv-reconnect-clock-20261227.md)通过 25 项合成回归。交接记录的封存双轨缺口为 1,444 ms，未证实与守卫等待有关 | 待关联本场封存证据，复核缺口和两侧解码，候选版本仍需实播自然重连 |
| AT-012 | 临时容器重建、租约接管有历史证据 | 授权的真实恢复窗口、旧代拒写和可见中断 |
| AT-018 | 登录流程和隔离验证有记录 | 已登录监听自然触发本人验证，核对单次交接、取消、原任务恢复 |
| AT-044 | 两平台守卫与异常分类有离线回归 | 实际身份、房间、租约和过期媒体拒绝链路 |
| AT-045 | 已核验房间优先 enter，保留 UID 与 reflow。临时库覆盖先发现及换绑 | 真实快速发现、绑定变化、回退和取流前复核分别留证 |
| AT-053 | 单飞、慢查询、排队后再核对及七个过期账号分批恢复。两路抖音有发现至首份媒体时延 | 多博主实际重启和慢请求组合，起点可信时计算发现 P95 |
| AT-054 | 共用状态机已验证连续离线 119 秒被 UNKNOWN 打断后，重新计满 120 秒。重复 LIVE 单飞有模拟回归 | 补双平台集成复测与同场真实取流次数、关场证据 |
| AT-055 | 90 秒时钟、同平台另一账号、停用重开、新轮询实例、另一平台独立。已补无等待指令的抖动、积压合并、取流与预取模拟回归 | 扩展临时库用例和进程级恢复待验。按 PRD 使用模拟限频 |
| AT-056 | 有身份退避和授权恢复回归 | 验证等待保留最近结果，取消后不重放，真实恢复前复核目标 |
| AT-057 | 已有直播调度与优先顺序要求 | 接入作品后验证并发总量、页间让出及增量不饥饿 |
| AT-058 | 本轮两种游标与作品候选查询在同一临时库核对 | 尚缺作品分页实际抛出限频、两方向真实调度链和重启 |
| AT-059 | 已有抖音专属会话与验证交接 | 同时遇到验证，核对唯一窗口、游标不动、取消和错峰补查 |
| AT-062 | [离线对比](../poc/POC-03/poll-comparison.md)保留 30 秒实验周期 | 真实 A/B 暂缓，正式监控仍为 5 秒 |
| AT-063 | 离线对比和抖音发现回归 | 实际 A/B 暂缓，联合验证等待作品接入 |
| FLOW-17 | 双平台绑定、房间归属、发现回退有记录。两路抖音已取得发现至打开 FLV 和收到媒体的时间 | 现行策略下从实际开播到发现的完整证据，补 B 站新版场次 |
| CAP-02 | 双平台真实建场与封存有历史记录 | 当前版本连续场次和监控状态转换 |
| CAP-03 | 合成五路与隔离盘压力有记录 | 业务卷硬配额、真实五路或经批准的等效容量证明 |
| CAP-04 | 恢复原片、租约和同运行重连有记录 | 自然中断、真实接管、同场续录与回放 |
| CAP-06 | 旧版 B 站回放与合成 Chrome 可定位 | 新版双平台封存后登录回查、跨断点与窄屏 |
| FLOW-13 | 恢复场次 30 片索引，新增 7 片派生检查通过 | 自然样本跨片 Range、HLS 播放及 429 恢复 |
| UI-004 | 合成页面验证后台播放与标签切换 | 关闭和重开真实直播标签时采集继续，研究场景留待对应模块 |
| UI-006 | 历史时间轴、缺口提示及合成回放可核对 | 新版双平台多缺口定位，缺片仍返回文字 |

## 本轮改动和回归

依照 [ADR-059](../../adr/ADR-059.md) 复用已有监控游标与 [PlatformSessions](../../../backend/src/finintel/auth/platform_sessions.py)。[共享查询](../../../backend/src/finintel/collection/monitor_limits.py)在平台内检查直播和作品已登记的限频，来源开关不影响期限。[LivePoll](../../../backend/src/finintel/collection/live_poll.py) 在选取目标、EOF 复查、排队后及业务读取守卫中复核。较短的第二次限频不缩短已有期限，热重试发现目标失效时结束该轮。没有增加监控通道、平台请求或后台服务。

- 新增的 `bash scripts/test_m1_pipeline.sh --monitor-check` 在修复前 4 例失败，原守卫只核对账号。修复后首次联跑发现旧测试留下 120 秒冷却，后续两条抖音用例被拦。改为在临时库内结束各例自己的模拟期限，保留正式拦截。
- `bash scripts/test_m1_pipeline.sh --live-recovery` 含上述案例、原专用角色与录制链路回归。用本机已有镜像启动独立 PG17。测试账号、媒体和平台响应均为合成。
- 在 backend 运行 `.venv/bin/python -m pytest -q --tb=short tests/test_{auto_capture,recording_prefix,recording_read,recording_supervisor,spool_tail_recovery,douyin_discovery_retries,douyin_offline,identity_recovery}.py`。首次 393 通过、1 项临时套接字受限，获准重跑 394 通过，退出 0。保留 Starlette 客户端弃用提示。变更的四份后端文件通过 Ruff 及 mypy。
- 尚未接入作品调度，游标之外的账号解绑删除、已发出的请求及媒体长连接不在本轮冷却证明范围内。

下一场在授权范围内按平台账号、绑定版本、场次和运行记录发现时间、首包、连续收件、缺口、封存、回放、任务及费用。未知真实开播时间时只计算发现至首包耗时。分别记录自然场次与隔离故障，禁止主动制造风控或中断在途录制。

## 最终复测与定向发布

- `bash scripts/test_m1_pipeline.sh --live-recovery` 在临时 PG17 完成 4 项监控冷却、11 项角色与通道、160 项业务回归，退出 0。后续复核发现旧轮次迟到的 90 秒限频会被较新轮次的 5 秒期限挡掉。补丁仅在两次均限频时延长已有期限，不以旧观测覆盖新状态。最终 `bash scripts/test_m1_pipeline.sh --monitor-check` 4 项通过，在 backend 执行 `.venv/bin/python -m pytest -q tests/test_auto_capture.py tests/test_entrypoint_imports.py --tb=short` 173 项通过，均退出 0。
- 北京时间 10:44:51 至 10:46:11，按 `0d3f108d` 更新 finintel-demo 的 Collector。沿用 ADR-311 实际挂载，替换 live_poll.py 并新增 monitor_limits.py。运行镜像断网导入成功，九服务健康。基线、配置和回退差异验证后，确认无在途扫码，切换前重新检查录制。使用原 Compose 配置叠加本轮只读挂载并执行 `up -d --no-deps --no-build --pull never --wait --wait-timeout 105 collector`。准备与发布退出 0。各次保护检查均未发现受保护对象，未使用豁免。挂载 291 份文件与容器逐项一致，镜像未变，其余八个服务实例未变。未替换版本有差异的 API 和 Worker。
- 10:46:49 在只读事务复核，B 站 1 个、抖音 2 个启用监控账号均 OFFLINE，末次成功观测在 10:46:45～47。上次发布基线以来仍无新场次，不能判定实播已通过。下一步继续核对自然样本。
- 仅切换源码，无迁移、清理和主动平台测试。回退材料保留在 `data/releases/m102-collector-0d3f108d/`，核对原挂载与 `rollback.json` 并重查保护后只回退 Collector。本轮未执行回退。媒体换线和新取流各有独立守卫，此次证据仅适用于直播监控、EOF 与热重试再探测及候选查询。

## 12 月 27 日上午两路实播与后续候选版本

### 运行版本的只读样本

在 finintel-demo 按发现时刻查询，Collector 仍使用 `0d3f108d` 的挂载。表中两个样本均来自该版本。后续限频补丁尚未切换，不能用这两场为补丁验收。

```sh
backend/.venv/bin/python -B scripts/check_live_samples.py --since 2026-12-27T10:46:11+08:00
```

北京时间 11:08:55，查询退出 0，无截断。两个样本都处于 ACTIVE，均为第 1 次录制运行，状态 RECORDING，协议 FLV，媒体尝试次数 1。最近一次打开的时间可能因同一运行换线而更新，因此首份媒体单列。

| 平台 | 发现时间 | 发现至最近成功打开 | 发现至首份媒体 | 已登记音频分片 | 已登记视频分片 | 已登记缺口 |
|---|---|---:|---:|---:|---:|---:|
| 抖音 | 10:54:24.609465 | 342.721 ms | 378.719 ms | 165 | 0 | 0 |
| 抖音 | 11:08:00.127950 | 1089.368 ms | 1185.560 ms | 1 | 0 | 0 |

两场实际开播时刻和重连计数均未填报，无法据此计算开播发现延迟、P95 或断言无重连。首场已登记音频分片从 11:06:53 的 143 增至 165。自动录制启用[延后归档](../../../backend/src/finintel/entrypoints/auth_collector.py)，[视频登记](../../../backend/src/finintel/recording/lease.py)与在录音频进度分开。封存前视频登记为零无法判断画面采集是否完整。后续需复核终态、下播事件、音视频归档、真实缺口和回放。并发两路不能替代连续两场或五路容量验收。

11:12:11 使用 `b6c1cf8a` 的脚本复查，两路均在原运行中，音频登记分别增至 195 和 23，视频登记和已登记缺口仍为 0。11:12:12 门禁再次退出 2，保护对象及唯一豁免未变，未执行部署。

[查询脚本](../../../scripts/check_live_samples.py)复用原门禁的本机目标校验，限定只读角色、300 ms 锁时限和 3 秒查询时限。按运行列出最近 30 行，明确截断，保留无运行场次。仅返回允许的时间、状态、协议和计数，隐藏对象标识、房间和媒体地址。缺少记录或事件顺序不可信时，对应耗时保留 null。不能用本命令代替发布门禁。

### 候选版本的离线回归

- `01b1c7fa` 在[双平台录制](../../../backend/src/finintel/recording/bili_trial.py)复用 ADR-059 平台冷却查询，覆盖启动前、官方请求排队后、监控候选、缓存换线、预取和每次 HLS 资源读取。已有冷却沿用可恢复的观测失新处理，避免重复写成上游新拒绝。仍在到达的 FLV 不因其他账号冷却而断开。HLS 已下载完整分片仍交付，后续片段需要新请求，若受限会暂停取流并保留续录资格。
- `7db59c32` 把预取实际接到的限频交回本平台的 [LivePoll](../../../backend/src/finintel/collection/live_poll.py)。原流恰好恢复时保留登记，不能因取消预取丢掉限频。FLV 重连及 HLS 取片收到明确拒绝时，已收媒体走正常封存。登记超时则本运行停止新请求，封存后交回轮询器。模拟写入超时只验证该运行的处理，未验证整个数据库不可用时的跨进程保障。媒体出口的四字节限频状态不携带等待秒数。
- `fe52ed69` 核验无 Retry-After 时有界指数退避的抖动、明确期限优先和积压合并。七个过期账号按最早到期优先，在四个模拟时刻分别调度 2、2、2、1 个，每账号只检查一次。该实验只覆盖直播监控调度。未增加真实平台调用、调度通道、第三方依赖或数据库结构。
- 在 backend 运行 `.venv/bin/python -B -m pytest -p no:cacheprovider -q tests/test_media_cooldown.py tests/test_auto_capture.py tests/test_hls_input.py tests/test_entrypoint_imports.py tests/test_recording.py::test_offline_requires_continuous_confirmation tests/test_recording_bili.py::test_session_identity_and_offline_window --tb=short --maxfail=2`，255 项通过，退出 0。含 24 项[内存媒体边界](../../../backend/tests/test_media_cooldown.py)。早期测试漏计抖音使用备用清单前的官方 FLV 查询，另有异步会话夹具未实现上下文协议，均已修正并复跑。变更的后端文件通过 Ruff 和 mypy。
- [扩展临时库用例](../../../backend/tests/integration/test_collector_credentials.py)已加两平台取流守卫的 89/90 秒边界。前次 4 项通过覆盖的是扩展前的用例。10:54:58 起李大霄在抖音的直播会话、直播监控、录制运行和租约均受保护。11:08:55 复查仅豁免申明辉的抖音四类对象，门禁退出 2。未在录制期间执行扩展 PG17、整链路重测、构建或部署。
- `backend/.venv/bin/python -B -m pytest -p no:cacheprovider -q scripts/test_live_samples.py` 21 项通过，退出 0。覆盖无运行、重连、非法时间、快照截断、脱敏和非本机拒绝。查询选择逻辑使用内存数据，真实本机快照另见上表。
- 待保护解除，先跑 `bash scripts/test_m1_pipeline.sh --live-recovery`，再核对待发提交、运行挂载及合并版本，仅切换 Collector 所需文件。保留原版本用于同样受门禁保护的回退。无迁移，无清理。本轮未执行回退。

### 11:08 场中断与原件核验准备

北京时间 11:45:38，按上文同一下限复查，查询退出 0、无截断。10:54 场首轮仍在录制，音频登记增至 536 片。11:08 场首轮在 11:15:58.442 中断，场次于 11:18:01.664 关闭。录制运行仍为 `INTERRUPTED`，已登记 39 片音频、0 片视频。已登记缺口数为 0，不能证明录像无缺失。AT-001、AT-003 和 AT-054 保留待验。

11:37 的只读运行元数据可以唯一定位首轮，输入记录为 FLV、95,138,505 字节，媒体校验仍为 `PENDING`。原始输入记录了 18,600 个媒体标签，时间跨度 454,853 ms。原件观测使用 `repair=False`，派生会另外检查时间戳和重播。仅凭计数与异常类别无法断定中断原因，也没有对真实文件作摘要确认。

- `2d8b51bc` 新增[只读入口](../../../scripts/check_closed_flv.py)和[派生诊断](../../../scripts/inspect_flv_timeline.py)。复用现有输入核验和 FLV 解析器，不改录制、修整阈值或恢复判定。首个被拒标签与触发解析的当前位置分开记录，覆盖缓存重放和文件末尾。输出不含媒体内容。
- 在合入 `8515d6fa` 的 `bea75f55` 快照执行 `PYTHONPATH=backend/src:scripts backend/.venv/bin/python -B -m pytest -p no:cacheprovider -q --tb=short scripts/test_check_closed_flv.py scripts/test_inspect_flv_timeline.py scripts/test_live_recovery_check.py scripts/test_live_samples.py backend/tests/test_flv_timeline.py`，117 项通过，退出 0。其中[入口测试](../../../scripts/test_check_closed_flv.py) 19 项、[合成解析测试](../../../scripts/test_inspect_flv_timeline.py) 30 项。四份新脚本的 Ruff 检查、格式检查和严格 mypy 均退出 0。
- 11:47:51 从本机仓库执行[关场检查](../testing.md#关场后只读检查-flv)，门禁退出 2。李大霄的抖音直播会话、直播监控、录制运行和租约仍受保护，未使用豁免。没有读取真实媒体，未运行扩展临时库测试、部署、恢复写入、迁移或清理。诊断脚本独立于运行服务，撤回脚本即可停用。
- 待保护自然结束，先核验原件，再独立复查已封存的 7 片、索引所示第 8 片尾段和跨片双轨边界。首个派生拒绝位置即使得到复现，仍需与实际出错阶段对齐。回放登记和下游覆盖率必须分别验证。

### 10:54 场自然重连与分片边界

北京时间 11:51:10 和 11:53:42 复查同一下限，均未截断。运行挂载仍指向 Collector `0d3f108d` 和 Web `0b8e2853`。与本地主线相比，Collector 的 `reconcile`、`bili_trial` 摘要不同，本次观察只归属在用版本。

| 证据 | 实际观察 | 验收边界 |
|---|---|---|
| 同场连续运行 | 发现时间 10:54:24.609465，首轮 10:54:24.660553 启动。11:50:30.581610 再次打开 FLV，媒体尝试 2 次、流重连 1 次。11:53:42 仍是同一轮 RECORDING，音频已登记 623 片 | 发现至首份媒体仍是 378.719 ms。再次打开距发现的 3,365,972.145 ms 不能当作重连耗时 |
| 连接估算 | [FLV 连续性处理](../../../backend/src/finintel/recording/flv_continuity.py)按本机收件时钟估算最近接续间隔为 1,507 ms | 首个完整媒体标签到达时可更新。连接打开、更新计数与接收媒体分步写入 |
| 音频登记 | 11:51:45 时 602 片序号连续，无重叠。唯一正间隔出现在序号 594 的终点 3,363,598 ms 和 595 的起点 3,365,317 ms 之间，相差 1,719 ms。11:53:43 再查边界未变 | 登记时刻与媒体时钟分开。音频分片间隔不能代替双轨核验 |
| 封存与缺口 | 11:53:43 全场已登记缺口数为 0，未登记视频。该时刻门禁退出 2，李大霄抖音四类对象仍受保护，无豁免 | [延后归档](../../../backend/src/finintel/recording/deferred_archive.py)完成后再查。未读取媒体、未部署 |

复核方法为只读事务，角色 `finintel_app`，锁等待 300 ms，语句限时 3 秒。按完整发现时刻和运行序号 1 关联分片。每轨按 `sequence_no` 排序，以 `lag(end_ms)` 与当前 `start_ms` 对照。封存后以区间 `[3363598, 3365317)` 定位两轨相邻分片和重叠的 `recording_gaps`，核对起止、原因、精度与可播放边界。若没有重叠记录，需结合实际解码与时间映射核实，不能根据两次观察直接补写。

[采样脚本](../../../scripts/check_live_samples.py)增加最近成功打开时间和 FLV 最近重连估算，HLS、未确认重连及无效时间不套用该估算。执行 `PYTHONPATH=backend/src:scripts backend/.venv/bin/python -B -m pytest -p no:cacheprovider -q --tb=short scripts/test_live_samples.py scripts/test_check_closed_flv.py scripts/test_inspect_flv_timeline.py scripts/test_live_recovery_check.py backend/tests/test_flv_timeline.py`，126 项通过，含 30 项[样本测试](../../../scripts/test_live_samples.py)。两份脚本 Ruff、严格 mypy 和本机只读样本查询均退出 0。无需迁移，可单独撤回这次采样变更。

### 12:07 复查与 AT-003 验收修正

北京时间 12:03:24、12:07:20，沿用上文只读条件复查 10:54 场。重连后首份媒体于 11:50:30.595501 到达。检测到中断至恢复耗时 1,506 ms，前后媒体收件间隔 1,507 ms。已登记音频分别为 727、771 片，序号 594 与 595 之间的 1,719 ms 空档仍在。首轮持续录制，未取得正式双轨核验结果。11:58 和 12:07 门禁均退出 2，李大霄抖音直播会话、监控、录制运行及租约受保护，无豁免。11:58 复查在用挂载仍为 Web `0b8e2853`、Collector `0d3f108d`。

| `bc2028db` 核验位置 | 新增证据与判断边界 |
|---|---|
| [只读验收摘要](../../../backend/src/finintel/recording/acceptance.py) | `run_evidence` 分运行列出重连次数、最近 FLV 接续估算、收件间隔、恢复耗时与核验状态，未知保留 null。`reconnections` 仍描述跨运行接续。两种证据不能互代 |
| [回放索引](../../../backend/src/finintel/recording/playback.py) | 外层 `items` 与片内 `media_gaps` 分别受 8,192 项上限约束。修复同表混查时截断合法记录、片内项超限和直播补区间后超限。片内缺口必须是完整、非负且递增的 PTS 区间。冲突返回既有 409，禁止把墙钟估算解释成逐包证据 |
| [录制诊断口径](../../../backend/src/finintel/recording/quality.py) | 报告保留外层 `gaps` 和索引覆盖率，单列 `media_gaps`、`media_gap_pending`。索引覆盖率 100% 仍可能有片内双轨缺口。通过封存与解码核对、前后索引一致且单轮正常结束、证据充分时，`video_without_gaps_ms` 从登记片长扣除已核验片内缺口的并集。片间空档、重连估算不重复相减 |

- [模拟回放查询](../../../backend/tests/test_playback_evidence.py)在修复前复现 11 项失败。缩小上限测试两组各达上限、额外一条及直播窗口补间。另以[合成回放](../../../backend/tests/test_recording_acceptance.py)验证片内及跨片缺口、核验待定、未知、同轮重连和核验期间索引变化。合成的 1,719 ms 双轨缺口只用于检验报告，不能推定本场的音视频都缺失这么长。
- 导出 `bc2028db`，在 backend 执行 `PYTHONPATH=src .venv/bin/python -B -m pytest -p no:cacheprovider -q --tb=short tests/test_{recording_acceptance,playback_evidence,archive_hls,archive_check,recording_read}.py tests/test_media_discontinuity.py::test_only_dual_track_uncovered_interval_is_reported`，158 项通过，退出 0。Starlette 提示测试客户端依赖弃用。四份变更文件的 Ruff 格式、检查和严格 mypy 均退出 0。未修改双轨检测的 250 ms 门槛。跨越很短片间空档时，裁剪后的两侧可能都低于门槛，仍须保留原始包边界复核。
- 核对[历史观察](acceptance.md)和[持久化切换](../M0-03/persistent-deployment.md)，本机 `docker ps -a --filter name=finintel-m102-observe` 未找到在用或已退出的观察容器。发布目录 `persistence-jVum5h` 的两份旧采样分别为 96 和 97 条，前者完全包含在后者中。最长 5,766 秒，无法证明切换后的独立 72 小时窗口完成。未启动观察容器。
- [11:08 中断场](douyin-live-20261227-1108.md)仍按关场检查顺序执行。保护解除后复核原件、CSV 和 7+1 个 MKV，独立校验分轨包时间与解码。10:54 场等待封存和延后归档结束，再对照双轨扫描结果、运行证据、缺口登记和回放。未读真实媒体、补登记或重发下游请求。本轮无迁移，未切换服务。只读命令可独立回退，后续 API 与 Web 切换须核对兼容性及各自回退包，保留并行变更。
