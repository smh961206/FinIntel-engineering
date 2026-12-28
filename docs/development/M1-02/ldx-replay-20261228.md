# 12 月 28 日晚间抖音下播与回放复核

M1-02、M1-05、M1-09、M1-11，UI-042、D07-09、D07-15。关联 [ADR-300](../../adr/ADR-300.md) 和 [ADR-322](../../adr/ADR-322.md)。时间均为北京时间。以下为单场证据，不替代双平台连续实播与完整性验收。

## 场次 43c0548f

| 时间 | 原始证据 |
| --- | --- |
| 19:41:52 | 发现直播，首次媒体耗时 702 毫秒。全场 803 轮均有耗时，789 次直播，14 次离线。 |
| 20:57:36 至 20:57:55 | 最后收件后 4 秒出现停滞，20:57:50 发紧急通知。首次离线探测耗时 22.304 秒，结果晚于提醒约 5 秒。 |
| 20:58:05 | 运行以 FINALIZE / FlvContinuityError 结束。另有处理器 EARLY_EXIT，不能据此断定二者因果。 |
| 20:59:58 至 21:00:08 | 关场，原通知随后解除。 |
| 21:06:20 | 既有独立录像更正已登记。此次排查未重复写索引，也不能归功于稍后发布的自动补偿。 |

复核 5 份原始输入共 1,129,655,437 字节及摘要。严格派生在视频标签 295287 拒绝。脚本头后关键帧 DTS 从 921404523 回退至 921400705，超出 2 秒锚点处理上限。只读逐标签比对确认连续 251 个音视频标签与之前逐字节相同，随后仍有新帧。保留原始材料，未放宽阈值、未裁尾。独立 MKV 可回放，原 FLV 派生仍拒绝。

- 76 段录像累计 4,538,426 毫秒，时间轴跨度 4,538,454 毫秒。14 个片间空档合计 28 毫秒，未发现已核实的片内双轨缺口。缺少独立应录清单，不能推出整场零漏录。
- 实际 API 读取为 CLOSED / RECOVERED / PARTIAL。回放派生路径按 0、2281277、4500952 毫秒抽取三段，ffprobe 检出双轨，FFmpeg 严格解码各 3 秒通过。发布后独立 Chrome 登录本机，实际三个位置均解出 1088 × 1920 视频帧及音频，诊断出现“录像已恢复”，未见原空态。未连续播放整场。
- 保护通过后运行 check_recording_evidence.py --since 2026-12-28T16:56:32+08:00 --closed-preview。部分核验阻止检查文件，候选容量未知，可释放 0 字节。未删除、转移或覆盖真实文件。

## 同因排查及改动

按数据库可见性、退役标记、非合成运行、视频登记和历史通知交叉复核。检查 27 个账号（抖音 18、B 站 9），历史样本覆盖 5 位博主 81 场、166 次运行。当前可见未退役的 4 场 6 次运行均有登记。12 月 27 日 11:08 抖音场次 232674d4 也有 FLV 连续性异常，已隐藏或退役，未补登。另有两场抖音临近关场停滞，B 站 9ac1668a 有 5 次场中提醒，不能仅依时间判为误报。未逐个读取其他博主的媒体内容。

- notice_live 首次停滞区分旧直播结果和新探测。原有紧急事件保留解除证据，录制器不会因等待通知而延迟重连。
- reconcile、flv_retry、deferred_archive、supervisor、media_discontinuity 对确定的最终 FLV 异常优先核验独立 MKV。空闲补偿只选同代次近期候选，逐片让行，不重复登记。重新开播时已启动的一次检查可能需运行至当前步骤结束。
- live_read、reclaim_status 与直播工作台、播放器、诊断时间轴分别反映平台、封存、可回放范围和副本保护。恢复后保留失败记录及未核验状态。

## 交付与回归

修复 49aaf664，测试 ab8e29fb，主线 fe875303 已推送。按 ccda9caa 中本项改动与实际挂载基线逐项核对，在 finintel-demo 持发布锁独立切换 Web、Scheduler、API、Collector。每次先从主线执行 `backend/.venv/bin/python -B scripts/check_live_recovery.py --service 服务名`，切换前复查，均无受保护对象。逐个 --no-deps，另外 8 个实例保持不变。前三次保留原录制器，最后 21:32:28 单独切换录制器，重启计数 0，健康正常。逐服务记录位于本机 data/releases/replay-ccda9caa-ldx-release-43c 下的 *.verified.json。无迁移，无 Worker 切换。回退须重新持锁核对当前基线和保护，按服务恢复原挂载，保留独立恢复审计及媒体。

下列通过项退出 0。各组有重叠，不累计。

- backend 下 `PYTHONPATH=src:tests .venv/bin/python -B -m pytest -q tests/test_{notice_live,recording_read,closed_flv_retry,recording_diagnostics_unit,recording_prefix,recording_supervisor,media_discontinuity,flv_timeline,input_recovery}.py` 256 项通过，含 3818 毫秒回退和 251 标签重传。Starlette 测试依赖有弃用警告。后端改动 Ruff、mypy 通过。
- `bash scripts/test_m1_pipeline.sh --recording-reclaim` 临时库 2 项与 5 项通过。沿用同脚本隔离 PG 环境，pytest -m integration 定向执行 test_recording_tail 的独立恢复用例、test_notice_live_pg 和 test_recording_reconcile，空闲用例先行，10 项通过。
- Web 下 `pnpm run build` 和改动 ESLint 通过，有构建分块提示。Vitest 并行时两项超时，`pnpm exec vitest run --maxWorkers=1 src/pages/LivePage.test.tsx src/pages/live/{LiveWorkbench,Playback.recovery,RecordingNotice}.test.tsx src/test/{webCurrent,experience}.test.ts` 238 项通过。隔离 Chrome 合成样本 1440 和 390 像素下封存失败、恢复后播放和弹窗通过。
- `bash scripts/test_m1_pipeline.sh --live-recovery` 全量首次退出 1，集成阶段 162 通过、5 失败。共享库其他直播导致空闲用例让行，已补忙闲分支并定向复测。其余 4 项在改动前 7444f105 同样失败，涉及 test_late_gap_hides_crossing_breaks_without_resending_published_window、test_analysis_pipeline、test_resume_truncated_summary 两个参数。未重跑完整套件，不标全绿。

下一次自然实播复核新提醒与自动补偿，重点检查关场到首次可回放间隔、跨账号开播让行及不重复登记。移动真机、全部历史媒体可读性、双平台连续场次及真实副本回收仍待验。

## 21:46 下播主状态与回放可用性复验

M1-11，UI-042。上一版把封存恢复结果同时放在主状态和诊断明细中，导致正常下播后仍突出“录像已恢复”。1bbcf89b 调整 sessionPresentation.ts 和 recordingProcessData.ts，让列表、详情和搜索共用下播判断，诊断与复制文本按同场索引判断回放。没有更改录制、封存规则、通知或清理保护。详见[交互说明](../../design/ui-ux/monitoring.md)。

- 在 apps/web 执行上节同一组单进程 Vitest，6 个文件 240 项通过。RecordingNotice.test.tsx 覆盖双平台、正常停录与恢复登记、网络中断、待核查和同场索引的空、过期、错场、部分不可用及读取失败。修正测试数据缺少的 segment_id 后，pnpm run build 与三个改动文件的 ESLint 通过，保留分块提示。隔离 Chrome 合成视频在 1440、390 像素下封存失败和登记后播放共 4 组通过。
- 持锁按主线检查 Web，切换前后无受保护对象。仅 --no-deps 更新 Web，49 个静态文件 HTTP 校验通过。录制器 100dbca44c3a 及其他 7 个实例不变，健康正常。无迁移，回退仅需复核门禁及基线后恢复原 Web 绑定。
- 21:46:32 保护复查清零后，独立 Chrome 本机登录打开同一真实场次。页头「已结束」，诊断「已下播 · 有回放」，已索引 76 段，恢复登记及 FlvContinuityError 明细保留。开头解码 1088 × 1920 视频和音频通过。属于历史场次复验，不能代替下一场自然下播验证。

## UI-042 关场后录制诊断按钮持续转圈

复查 43c0548f。详情返回 CLOSED、RECOVERED、PARTIAL，回放索引有 76 段 VIDEO，media_gap_pending 为真。该字段也包含临时分片仅部分核验和延期归档，不能判断是否有任务在运行。原入口把任意待核验当作进行中，查看异常后红点消失仍一直转圈。

3689ec34 修改 RecordingDiagnostics.tsx、RecordingNotice.test.tsx 与[页头规范](../../design/ui-ux/monitoring.md)。只根据启动、录制、等待重连、等待重试和封存中的运行状态显示进度。诊断详情、复制文本、异常红点、回放缺口判断及清理保护继续保留。同步核对 LivePage 的索引传递、Playback 与 confirmedGap 的保护条件，未更改服务端核验语义。

在 apps/web 下，新增双平台和恢复场景断言在旧代码复现 3 项失败。修复前后的样本均包含待复核证据。合入 72a63dae 等并行变更后在 09f3f500 执行 `pnpm exec vitest run --maxWorkers=1 src/pages/live/RecordingNotice.test.tsx src/pages/LivePage.test.tsx src/test/webCurrent.test.ts src/test/experience.test.ts`，188 项通过。改动文件 ESLint 和 `pnpm run build` 通过。保留 jsdom 媒体 load 未实现和构建分块提示。隔离 Chrome 使用合成 MP4，1440、390 像素均复测封存失败与恢复登记、无常驻转圈、弹窗关闭后焦点返回，恢复场景解码通过。没有使用用户浏览器会话。

等待并行发布释放锁后重新核对 Web 及录制器。22:02:58 仅用 --no-deps 切换 Web。切换前后主线 `backend/.venv/bin/python -B scripts/check_live_recovery.py --service web` 均无受保护对象。49 个静态资源 HTTP 校验通过，健康正常，录制器 4765fc221792 和其余 7 个实例保持不变。无迁移。回退仅需持锁、复核基线及门禁后恢复原 Web 绑定。该轮真实场次核对限只读数据，未重新登录用户页面，下一场自然实播待验。

## 12 月 28 日晚 P0 根因修复

M1-02、M1-09。AT-053～055、UI-029、UI-042 的下播、封存与通知路径，关联 [ADR-147](../../adr/ADR-147.md)、[ADR-300](../../adr/ADR-300.md)、[ADR-322](../../adr/ADR-322.md)。2a335148 合入主线 5c92bb12。本节补充上文旧版时间轴拒绝记录，不改写历史事件或媒体。

- 在线派生与离线重放共用 flv_timeline.py。continuous_processor.py 保存版本 4 统计。5 份原件摘要、场次、运行、代次、挂载均核对，逐卷复查录制保护。尾部为 251 包、脚本头、257 包、脚本头、255 包。第二组在重传后新增 6 包，第三组完整匹配到上一组最后一帧画面，原组另含 2 包音频。旧实现于 921404523 毫秒后拒绝。候选在全部原件上仅从派生流去除已逐字节证实的 506 个重复包，保留 295288 个媒体标签，无尾部残字节。FFmpeg 复制双轨至空输出退出 0。用本场编码头与末尾实际标签在内存封装 MKV，ffprobe 核对 87 个视频包、170 个音频包，FFmpeg 单线程 -xerror 双轨解码退出 0。未全场重新转码，未改动已经可看的 76 段。
- notice_live.py 区分旧探测、异房间、停录收尾、新探测和实际恢复，覆盖媒体停滞和应录未录。该次历史通知仍保留。未改变监控请求、平台轮询频率或在播自动重连。
- supervisor.py、reconcile.py、tail.py 在原锁、同场代次和空闲检查内只登记有充分证据的片段。全局录制保护在读取滚动批次、逐片摘要、解码、缺口复核和入库前生效。末片单独失败仍保留原失败原因、待核验及回收阻断。中间片失败、清单冲突、未提交前缀、保护状态变化均不能用本策略发布。检查按步骤让行，已经在做的单次读取或解码不会被强杀。

### 验证

- backend 下 `PYTHONPATH=src:tests .venv/bin/python -B -m pytest -q --tb=short tests/test_{flv_*,notice_live,recording_read,closed_flv_retry,input_*,online_replay,recording_diagnostics_unit,recording_prefix,recording_supervisor,media_discontinuity,spool_tail_recovery,live_reconcile}.py` 428 项通过，Starlette 测试客户端弃用警告 1 条。9 个改动 Python 文件 Ruff 和 mypy 通过。合入后重测时间轴、通知和空闲补偿 104 项及 `PYTHONPATH=backend/src:scripts backend/.venv/bin/python -B -m pytest -q scripts/test_{inspect_flv_timeline,check_closed_flv}.py` 49 项通过。
- 沿用 scripts/test_m1_pipeline.sh 在隔离 PG17 运行 `python -m pytest -v -m integration --tb=short tests/integration/test_{notice_live_pg,recording_reconcile,recording_tail}.py`，20 项通过。另在干净临时库单跑 test_deferred_spool_recovers_independently_closed_video 的两种关场样本，2 项通过。8 片均有效时全部登记，末片损坏时只有前 7 片进入索引，重试无重复登记，校验事件、摘要、审计及清理预览。各组有交集，均退出 0。未复跑含上文 4 个既有失败的全部流水线。

### 下一场自然实播核对

保留原约定的首场样本和录制保护。按自然发生顺序核对首次媒体、最后收件、停滞、首次离线、关场、首次登记及通知历史。对照上线时间，逐运行核对 derived_timestamps 版本、duplicate_groups、duplicate_tags、rebased_epochs、stop_error_stage。核对 independent_video_recovery 或 verified_prefix_recovery 的审计与重复登记情况。未触发重传或坏尾片时单列未触发，不把本次历史重放与合成故障当作新实播验收。

### 本机发布证据

22:01 至 22:03 持锁逐服务执行主线 `backend/.venv/bin/python -B scripts/check_live_recovery.py --service 服务名`，每次切换前复查。均无受保护对象。比对实际挂载、检查回退包和无网导入后，按 Scheduler、API、Collector 顺序独立 --no-deps 更新。调度器更新提醒，API 对齐 FLV 只读检查，录制器更新派生和空闲补偿。每次另外 8 个实例不变，前两次保留原录制器。22:02:35 录制器切换完成。三者均 running、重启数 0。抖音 3 个、B 站 1 个已启用账号均有切换后成功轮询，检查时均为离线。Web、Worker 和数据库未作本项变更。无迁移。回退须持锁按服务复核当时运行基线和保护，恢复对应绑定。三份核对记录位于本机 data/releases/replay-5c92bb12-fi-tail-release 下的 *.verified.json。

22:03 发布后执行 `PYTHONPATH=backend/src:scripts backend/.venv/bin/python -B scripts/check_closed_flv.py --detected-at 2026-12-28T19:41:52.113027+08:00 --run-no 1`，退出 0。API、Collector 与当前解析器摘要一致，295799 个标签，已识别重传 506 个，修整及重基均 0。此前相同原件在同一脚本中被拒绝。此次验证的是历史原件派生能力，不更改旧场次封存结论。22:02:53 查询尚无新场次。原只读跟进已更新，每 5 分钟检查首个自然场次，关场验收后停止。

## 12 月 28 日申明辉 B 站自然关场

M1-02、M1-09、M1-11，AT-053～055、UI-029、UI-042。[本机场次](http://127.0.0.1:8080/live/832deed5-5633-4e7c-8d42-5ab04e4ee6d4)。北京时间，184 次观测含 161 次在播及 23 次离线，均有耗时。22:13:32.024 发现，22:13:34.657 收到首份媒体。一次 FLV 候选 NOT_FOUND，耗时 536 毫秒，随后成功。候选状态可能对应 404 或 410，不能确定具体响应。相对计划最大完成差 4979 毫秒，包括该次请求 4931 毫秒。只运行一次，无重连。

- 最后收件 22:28:14.973。首次离线探测约 22:28:15.779 开始，15.931 完成，22:28:18.977 记录停滞。22:28:20.329 巡检已观察到该信号。22:30:16.089 确认关场，22:31:53.910 巡检成功，22:32:03 再查同场通知含已解除为零。没有停滞、失租或应录未录误告警。
- 22:28:29.198 首次登记，停因 OFFLINE，完整封存 FINAL。原始 FLV 3 卷、MKV 15 片、TS 148 片。清单摘要、场次、运行、代次及 15 片登记起止一致。派生版本 4，调整、重复组、重复包、重基均为零，未触发坏尾片、前缀恢复或整批补偿。
- 全局保护清零后，22:30:39.664 首次观察到 15 段可播放索引，22:30:41.154 首次实际解码成功。22:31:10.672 完成抽检。沿用回放派生，在 0、420002、879201 毫秒各单线程严格解码约 3 秒，H.264 1080×1920 和 AAC 48 kHz，分别解出视频 75、75、74 帧及音频 141、140、141 帧。无需人工恢复。观察时间不代表实际最早可播时间。未连续播放整场，本轮未对该场登录浏览器拖动验收。
- 420000～420002 毫秒为 PTS 片界，允许自动衔接，双轨核验未确认片内缺口。首次清理预览拒绝统计，复核见 [M1-05](../M1-05.md#毫秒级片界与跨博主排查)。未删除或改写业务数据。该场不能代替抖音实播、自然断流及长场验收。

下一场按北京时间 22:36:15 之后首个可见自然抖音场次，使用 check_recording_evidence.py 的 --platform douyin 筛选。每次先查所有账号保护。直播期间只读留证，等自然下播并全局空闲再核对封存、告警历史和直接回放的起中尾、浏览器拖动与跨片衔接。未触发的分支单列。
