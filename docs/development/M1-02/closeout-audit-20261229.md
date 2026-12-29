# M1-02 下播自动验收

2026-12-29，关联 AT-003、AT-004、AT-005、AT-012、UI-038。开发用量不可见。目标是让每场结束后都能核对录像、转写、校对、整场总结和本地账本。适用 [ADR-316](../../adr/ADR-316.md) 和 [ADR-327](../../adr/ADR-327.md)。只读验收不触发业务、改变任务状态、清理媒体或发起外呼。交付范围止于本机 Scheduler，不启用其他 P1 功能。

## 怎么查看

在本机查看 Scheduler 最近输出的核验记录，或者按场次标识只读复核。以下示例针对李大霄 12 月 28 日抖音晚场。执行前用主线 `backend/.venv/bin/python -B scripts/check_live_recovery.py` 复查保护。

```sh
docker logs --since 24h finintel-demo-scheduler-1 2>&1 | grep '^下播验收 '
docker exec finintel-demo-scheduler-1 python -B -m finintel.recording.closeout_patrol --session 43c0548f
```

按需复核省略场次时选择最近下播的合格场次。支持完整 UUID 或至少八位唯一前缀，可用 `--since 2026-12-28T00:00:00+08:00` 指定下播时间下限。时间戳为 UTC。退出 0 代表取得报告，2 代表暂缓、无样本或单场核验失败，1 代表入口或查询异常。取得报告不等于通过全部验收。

## 结果如何判断

| 项目 | 判定与边界 |
|---|---|
| 范围 | 只检查已下播的可见抖音和 B 站场次。跳过含合成或已退役运行的场次。没有录制时仍可报告缺失，未知终点保留空值。没有独立应录清单，无法发现未建场的漏录。 |
| 录制与音频 | 合并各轨重叠区间，分别列终点、登记时长和双向差集。诊断另用进度页核验后的缺口及空识别证据。录像登记差、录制断点和逐字稿缺口可能重叠，不相加。时间单位毫秒，每类区间最多展示前十处，计数与时长使用全集。 |
| 补偿 | 按运行复核清单、录像终点、补片来源、区间和 ASR 任务关联。只对证据匹配的 APPENDED 报补片时长。旧场无新版核验记录时不推算可补时长。已登记不证明已经转写。 |
| 转写与校对 | 按已登记输入核对当前任务状态、未恢复失败、未覆盖区间与已核实空识别。无任务或无输入不能判通过。未建单、多任务与多笔扣费分别列出。 |
| 整场总结 | 沿用正式阅读进度，READY 才认本轮发布且可读。计数和引用来自同版冻结报告，单独展示当前材料。中间页、旧报告、模拟稿或无正文不能证明本轮交付。 |
| 费用 | 按任务尝试关联 AgentRun、工具、预留与账本。同一供应商请求号跨预留或同一音频多笔正扣费列为疑似重复。同一预留的多条调整不重复计数。未知费用保留，缺请求号不作无重复保证。仅限同场本地记录，外部账单、跨场重复与供应商实际扣款仍需另核。 |

## 运行和回退

Scheduler 每 30 秒最多核对一场近七天下播的样本，优先未检查的场次，随后按到期顺序轮转。封存、音频、文字、总结待处理或单场失败两分钟后可再查，其他场次半小时后可再查。每次先核对全量录制保护，有保护对象则让行。只读一致性事务限制 12 秒，每条 SQL 不超过 3 秒，锁等待最多 250 毫秒，关闭查询并行。单场异常只记异常类型并让出本轮，不影响原有巡检。

结果首次及变化时写本机 Scheduler 日志。进程只保留复查时间与摘要，重启会重查。日志随容器轮换，不在业务库新增记录，不出站通知，不保留正文、请求号、媒体路径和密钥。若需要复核则用同一入口重新读取当前快照。长期连续在播超过观察窗口需在空闲时指定时间下限补查。

复用现有 stage_overview、read_progress、音频确认、退役、录制保护和本地费用关系。原巡检只报异常，逐场采样脚本只选首场，均保留原用途。无需新服务、第三方源码、依赖、迁移或模型。回退复查主线门禁、发布锁、并行版本及回退包，只切换 Scheduler，保留原有业务数据。

## 验证

- backend 下执行 `.venv/bin/python -B -m pytest -q --tb=short tests/test_{closeout_audit,analysis_progress_status,coverage,live_progress_reuse,notice_contract,notice_live,notice_read,progress_gaps,summary_progress_snapshot,summary_publication_status,worker_catchup,archive_audio}.py`，216 通过，1 条 Starlette 弃用提示。变更的五个 Python 文件 Ruff、mypy 通过。覆盖未知值、重叠、状态分离、隐私、轮转、单场错误和账本调整。
- 主线保护通过后 `bash scripts/test_m1_pipeline.sh --archive-audio`，临时 PG17 共 7 通过。包含其他账号在播让行、封存后未建单、补片重入和任务未交付判断。以上退出 0。
- 00:12 本机 Scheduler 内存只读复核五个可见历史样本，四场抖音、一场 B 站。按已登记材料核对，五场转写、校对完成，总结 READY，本地未见重复，四场仍有音频缺口。43c0548f 共 772 个转写任务成功，当前音频缺口 7756 毫秒。冻结报告 626 引用、两处缺口，含尾部未知。与[原件专项](../M1-03/integrity-20261228.md)相符。未重跑历史音频，未对真实供应商发起请求。
- 待自然出现新版补偿场次再核对补片、真实任务、费用和冻结报告。M1-02 正式前置、双平台连续样本、独立应录清单及长期运行验收保持原要求。

## 本机发布及问题收尾

- 自动验收提交 `ee4c9abd`。第一次将同组测试指向 Scheduler 实际候选源码时，79 项中通过 77 项，两个短断点用例失败。核对得知 Scheduler 仍在使用 `110da654` 版的 timeline/audio_gaps.py，旧条件要求登记缺口满一秒。历史修复见 [M1-07 关场记录](../M1-07-gap-20261228.md)，当时仅切换 API 和三台 Worker。
- 本次提交 `078c2b20` 在同一只读快照单列原始断点与逐字稿实际采用的投影，复用主线已修复的 audio_gaps。核对读稿、时间轴、冻结报告和进度查询入口。原用例保持不变，869 毫秒登记缺口在两种原因下均按实际音频空洞投影为 1230 毫秒，原记录不改写。片界差、投影和转写材料差集不可相加。
- 主线合并版 `43333ee7` 在 216 项上加 tests/test_audio_boundaries.py，229 项全部通过，独立 PG17 再跑 7 项通过。指向实际候选目录，执行 `python -B -m pytest -o pythonpath= -q --tb=short tests/test_{closeout_audit,coverage,audio_boundaries,progress_gaps,summary_progress_snapshot,summary_publication_status,worker_catchup}.py`，92 通过。镜像禁网导入、五场候选只读复验、Ruff、mypy、设计及 ADR 关系检查均退出 0。
- 北京时间 00:16:50 至 00:16:59 持发布锁从主线执行 `backend/.venv/bin/python -B scripts/check_live_recovery.py --service scheduler`，切换前后均无受保护对象。以运行副本为底，仅增补验收入口、两份核验模块、既有全量录制保护依赖与音频投影。核对镜像、配置及回退后执行 Compose `up -d --no-deps --no-build --pull never --wait --wait-timeout 95 scheduler`。实例 893222c425c3 → 18832a7f5c2d，源码摘要前缀 4c4fcd493abc → f16586c8ef85，重启次数 0。其余 8 个实例含录制器指纹 e5a2b0c97bc0 保持一致。九个实例健康。证据与回退引用位于本机 `data/releases/closeout-43333ee7/`，首版候选未启用。
- 00:17:15 复查无保护对象。实际容器按场命令 `--session 43c0548f` 读取本轮总结 READY、626 引用、冻结缺口两处，登记差 7756 毫秒。1570 笔本地预留已结，未结、同请求跨预留、同音频多笔正扣费均为 0。本次不触发转写、重发或修改原报告。
- 00:16:55 至 00:18:57 读取新实例首轮自动输出，五场各一条，核验异常 0。832deed5、43c0548f、747c087f、697109fc、ba43894a 的当前音频缺口分别为 0、7756、17780、2705、5228 毫秒。均与上线前只读结果一致。这些数值不等于实际丢失的语音时长，不据此推定漏录比例。

## 00:41 至 00:42 历史场次复核

北京时间，主线 c7030e4b。每次先执行 `backend/.venv/bin/python -B scripts/check_live_recovery.py --service collector`，本机 Docker 只读复查均退出 0，无保护对象。以下命令均退出 0，未访问平台、调用付费服务、切换实例或改动媒体。

- `docker exec finintel-demo-scheduler-1 python -B -m finintel.recording.closeout_patrol` 仍返回 832deed5。转写、校对完成，本轮总结 READY、166 条引用，本地未结与同音频多笔扣费均为 0。属于既有历史样本，不计为新场或供应商对账。
- `docker exec -i finintel-demo-api-1 python -B - --platform douyin --since 2026-12-27T10:54:24+08:00 --closed-preview < scripts/check_recording_evidence.py` 命中原场。AT-003 对应第 1 轮未退役，FINAL，160 段 MKV，回放索引 160 段 VIDEO、24 段 GAP。确认双轨断点 00:56:03.898 至 00:56:05.342，持续 1444 毫秒。索引间隔与双轨断点统计范围不同。预览因证据不完整跳过文件检查，可释放 0 字节。仍需核对断点两侧解码、实际回放及修复版自然重连。
- 同命令换用 `--platform bilibili --since 2026-12-26T18:58:38+08:00` 返回 28 日 22:13 场，排除。该入口只选下限后首个可见自然场，复核历史样本必须比对平台和发现时间。API 容器只读快照按原发现秒区间关联平台、会话与运行，用 `history.visible` 和 `recording_files_retired()` 复核。26 日 18:58:38.024180 的唯一运行对应 CLOSED、不可见、已退役、非合成。保留[六场快照](session-baseline-20261228.md)，停止该场补登与媒体复验。

## 00:52 至 00:55 抖音历史断点回放抽检

M1-02 / AT-003，2026-12-29 北京时间，代码 c7030e4b，开发用量不可见。主线 `backend/.venv/bin/python -B scripts/check_live_recovery.py --service collector` 在查询、两轮派生、Chrome 抽检与后端回归前均退出 0，四类对象均为空。`backend/.venv/bin/python -B scripts/check_live_samples.py --since 2026-12-28T22:36:15+08:00` 退出 0，截至 00:52:34 无新增场次，未截断。

以 API 容器只读快照按抖音、发现时刻 2026-12-27T02:54:24.609465Z、可见、已关闭、非合成、已结束且未退役精确匹配唯一运行。通过 playback_index 复核 media_gaps，断点在同一段 VIDEO [3360353,3421252) 毫秒内。使用 playback._status 核对可读后由 _derive 校验该 MKV 大小和摘要并生成临时 MP4。未通过业务 HTTP 路由，未改媒体和任务。

| 解码证据 | 视频 | 音频 |
|---|---:|---:|
| 整片解码帧数 | 1307 | 2546 |
| 断点前 3 秒帧数 / 最后帧起点（场内毫秒） | 65 / 3363853 | 123 / 3363745 |
| [3363898,3365342) 内帧起点数 | 0 | 0 |
| 断点后 3 秒帧数 / 首帧起点（场内毫秒） | 66 / 3365342 | 123 / 3365487 |

- 首次 FFmpeg 默认空输出报视频 DTS 重复，退出 0。用 ffprobe -show_packets 核对派生 MP4 的 1307 个视频包、2548 个音频包，各轨 DTS 非递增计数均为 0。复测 `ffmpeg -nostdin -v error -xerror -threads 1 -i clip.mp4 -map 0:v:0 -map 0:a:0 -fps_mode passthrough -enc_time_base:v 1:1000 -f null -` 无报错，退出 0。两轮 ffprobe -show_frames 按 best_effort_timestamp_time 加片起点所得结果一致。未改应用时间戳逻辑。
- Playwright 独立临时 Chrome 保留沙箱，内存拦截测试页和片段，其余请求拒绝。静音连续播放约 7.08 秒，1088 × 1920，requestVideoFrameCallback 在断点两侧取得片内 3500 和 4989 毫秒的帧，区间内 0 帧，音频解码计数 92815 字节，媒体错误 0，断言退出 0。确认本片可跨断点继续播放，未补回缺失内容，未判断缺失语音。
- 后端在 backend 下执行 `PYTHONPATH=src:tests:../scripts nice -n 15 .venv/bin/python -B -m pytest -q --tb=short tests/test_{media_discontinuity,playback_evidence,playback_timestamp_fallback,closeout_audit}.py`，31 通过，退出 0。前端 `pnpm --dir apps/web exec vitest run src/pages/live/Playback.archiveHls.test.tsx src/pages/live/confirmedGap.test.ts --maxWorkers=1`，37 通过，退出 0。模拟环境提示 load、pause 未实现，实际媒体解码证据仅来自上述独立抽检。

AT-003 保持待验。未验证整场封存完整性、产品登录页内拖动和跨片、真实 HLS 以及修复版自然重连。没有上线、重启、外呼、付费或回收操作。等自然样本期间优先复查 M1-14 已有任务续接与账本。

## 16:11 录制保护与副本核验

关联 M1-02、M1-05，AT-003、AT-012、AT-054、CAP-10。原单场入口仅查有效租约，封存及缺口入口仅查本场租约。复现两种误判，模拟他场监控受保护时仍得到 ARCHIVE_DECODED，模拟深层核验返回暂缓时被标为 INCONSISTENT。修复后统一检查全账号未关直播、监控、未结束录制、有效租约。媒体线程用新事务按片复查，TS 每五片一批。模拟保护出现时在读包前退出。BUSY 延后，暂停不算损坏或验收通过。直接缺口核验使用共享目录锁并在写入前复查，本轮未执行实际补登。

[主线合并、回归和发布](../M1-05.md#本机发布与实测)只切换 Scheduler 和 API。命令在主线录制检查清零后执行，均退出 0。自动巡检按同一数据库快照提供「副本保护」，不读取媒体或更改回收状态。

```sh
backend/.venv/bin/python -B scripts/check_live_samples.py --since 2026-12-29T00:00:00+08:00 --by-session
docker exec finintel-demo-scheduler-1 python -B -m finintel.recording.closeout_patrol --session 9b49fdcc
docker exec -i finintel-demo-api-1 python -B - --since 2026-12-29T00:00:00+08:00 --platform douyin --closed-preview < scripts/check_recording_evidence.py
```

- 截至 15:50 当日发现一场抖音，11:07:04.600 发现、13:16:42.762 确认关场。发现到首份媒体 653 毫秒，未取得真实开播时刻。只读取既有登记及巡检证据。旧版录制，中断后已独立恢复录像，不占新版双平台连续场次名额。
- 发布后预览核对 1362 次轮询，1343 次 LIVE、19 次 OFFLINE。索引 128 片 VIDEO、27 处 GAP。已闭合间隔并集 54 毫秒，已确认的双轨断点为 0 毫秒，仍有尾段未核。录像有音频未登记共 10659 毫秒，含尾部 10258 毫秒，不能与片界累加或当作整场漏录。既有网页复验见 [当日四项 P0](../M1-unattended-20261229.md)。
- 未取得完整封存及末尾确认，播放分片部分核验，输入超过当时的单次封装上限，封装未就绪，音频尾段冻结。API 跳过文件读取，候选字节未知，可释放 0。没有独立应录分母，漏录率、实际开播延迟及完整率仍待验。保留双平台各连续两场、修复后自然断流、真实守卫与接管、五路、72 小时和业务卷硬配额等正式门槛。

### 长场封装复查

16:28:27 再次运行上方按场查询，退出 0。当天仍只有这场抖音，1 次运行已中断，未结束运行 0。27 处登记间隔并集 54 毫秒，双轨已测缺口并集 0 毫秒。仍缺原始开播时刻、独立应录清单以及完整末尾核验。解除 1 GiB 限制不会补写这场的凭据，也不释放原件。新增的 [M1-05 长场合成验证](../M1-05.md#长场核验与分阶段回收)覆盖按容量分卷、封存、保护与还原，未增加自然开播场次。

17:37:08 本机 Scheduler 已启用 [48ef5576 的长场封装](../M1-05.md#长场版本发布)。17:37:33 先查全账号录制保护为空，再运行前述关场巡检。旧场显示「在长场封装启用前已关场，不自动回填」，保留录像缺口、尾段未核、部分 TS、转写及依赖阻断。真实回收关闭，独立重建未执行。录制器和所有其他实例未切换。17:39:38 再查当日样本仍仅上述 1 场，无长场版本启用后的新关场。

## 关场与回放的隔离验收

2026-12-29 19:03:19（北京时间）运行 `backend/.venv/bin/python -B scripts/check_live_samples.py --since 2026-12-29T13:54:49+08:00 --by-session`，退出 0。以发现时间筛选，返回 0 场且未截断。上文当天较早发现的场次仍按原结论保留。该查询不能推断漏录率或证明账号未开播。

[与 M1-05 联验](../M1-05-isolated-20261229.md)覆盖实际租约和封存流程、关场后补登、临时库转写派发、首中尾回放以及另一账号开播时的保护。媒体由 FFmpeg 生成，平台账号、授权和 ASR 均使用隔离样本。128 MiB 正式 MKV 读取变更仅在开发版。本轮未部署，不增加双平台各连续两场的正式验收计数。独立应录清单、真实开播时间、自然断流续录、本人验证恢复、同机并发与长期资源表现仍待对应证据。

### 身份复核自然暂停与录制保护

本机北京时间 19:37:32，隔离测试的主线守护检查检测到申明辉、抖音、直播监控，立即停止自己的测试。19:39:24 复查仅直播监控受保护，无未结束会话、录制和有效租约。19:40:22、19:41:57 只读确认其状态为 `UNKNOWN`，上次确认 `OFFLINE`，原因 `VERIFY`，诊断 `SESSION_VERIFY`。直播游标未安排下一次轮询。没有把未知当下播，没有重置游标或访问平台。

19:41:05 以已启用直播监控的有效账号分组。三个抖音账号最后成功时间分别落在 19:37:24 至 19:37:26，过去 30 秒成功数为 0。三个 B 站账号均在过去 30 秒成功，最后成功时间在 19:41:00 至 19:41:04。复核只取状态、归属、时间和聚合计数。其他抖音账号保留的离线状态已经过期，不证明其间没有开播。

同一身份的验证未通过时，[监控调度](../../../backend/src/finintel/collection/live_poll.py)暂停该平台的新检查。账号游标和[身份复核](../../../backend/src/finintel/auth/platform_sessions.py)独立。身份遇到验证时退避至少 900 秒，后台按期判断能否重新复核。本人可从平台授权进入「检查连接」并按抖音提示操作。恢复后须核对原平台每个账号的新成功时间，继续保留独立应录清单和真实验证过程的验收要求。

`cd backend` 后运行 `PYTHONPATH=src:tests:../scripts .venv/bin/python -B -m pytest -q --tb=short tests/test_collector_idle.py tests/test_identity_recovery.py`。首次沙箱不允许创建专属临时 Unix 套接字，51 项通过、1 项受阻。原命令在隔离临时套接字上复跑，退出 0，52 项通过。新增三账号测试覆盖同一身份暂停、另一平台继续调度、身份复核成功后原平台按并发额度逐个恢复。不连接真实站点、数据库、媒体或浏览器。该结果只证明调度逻辑。AT-018 的自然暂停已有证据，交互、原操作完成和实际覆盖率分别核对。

19:53:17 再查，3 个抖音账号最近一次成功时间在 19:53:14 至 19:53:17，3 个 B 站账号在 19:53:12 至 19:53:16，均已获得新离线结果并安排下一次轮询。19:53:24 通过主线录制保护检查，四类对象清零，重新从全新的临时库执行关场测试。已证实原监控恢复，无法据此判断由后台复核还是本人操作解除，亦无法从前后离线推断暂停期间没有开播。本轮未触发真实平台请求、重启服务或修改任何业务记录。

19:56:57 沿用 13:54:49 发现时间下限再次查询，退出 0，0 场、未截断。身份暂停期间是否错过开播仍无外部对照，不按零漏录统计。

## 晚间高码率回放与只读核验上线

北京时间 20:39 至 20:47 逐服务签收，见[本机发布记录](../M1-05-release-20261229.md)。20:48:04 主线全账号保护检查退出 0。抖音、B 站各 3 个启用账号均为 OFFLINE，最近 30 秒均有新成功结果。录制器全程使用同一实例。用 `scripts/check_live_samples.py` 的 `snapshot` 按场次查询，发现下限 `2026-12-29T20:17:48+08:00`，结果 0 场，未截断。只读核验以结束时间为准，单独核对 20:42:07.807358 以来无关场。两种口径不能互相替代。

20:49 只读核对近七日符合本次筛选条件的 604 片正式 MKV，无一超过 64 MiB。仅查另一套本机 DouyinLiveRecorder 的下载媒体、日志和数据文件修改时间，各类最后更新均为 12 月 26 日。缺少本轮独立应录清单，不能计算漏录率。AT-003、AT-012 的高码率合成复核不计入实播。两平台各连续两场、自然断流续录、本人验证恢复、五路并发及 72 小时稳定性仍待对应证据。

## 12 月 29 日 21:41 B 站跨轮中断与双轨断点

本机北京时间，场次 `d00eda60a183`，账号申明辉。新关场只读版生效后首次实播。21:52:55 全账号录制保护命中该场直播会话，处于 SUSPECT_END，当时两次运行均已结束，仍保留保护。21:53:16.711 自然关场，21:53:26 复查保护清零。未重启、停止或修改录制器。21:04 核对并行发布后的 API、主 Worker 和 Scheduler 保留了本次源码与只读许可，实播时录制器仍为 `a28314ac2600`，重启 0 次。

- 用 `scripts/check_live_samples.py --since 2026-12-29T20:17:48+08:00 --by-session` 同一快照入口及 API 容器 `python -B - --platform bilibili --since 2026-12-29T21:41:47+08:00 < scripts/check_recording_evidence.py` 取证。保护清零后再加 `--closed-preview`，均退出 0。118 轮中 94 次 LIVE、24 次 OFFLINE，耗时记录无缺失。首次发现 21:41:47.364785，首份媒体相隔 1,812 毫秒，实际开播时间未知。
- 第 1 轮 FLV 收件超时，21:48:34.218 结束，归档为 PARTIAL。第 2 轮 21:48:43.384 启动，21:48:45.713 收到首份媒体，21:51:15.797 因 OFFLINE 结束，归档为 FINAL。两轮各记录 1 次重连。按两轮收件时刻的最大间隔为 40,511 毫秒。第二轮内部停滞到恢复为 2,685 毫秒，收件最大间隔 7,715 毫秒。各时钟口径分列。
- 回放有 10 个 VIDEO、1 个 GAP，另有一个片内双轨断点。跨轮缺口为 [360320,406828) 毫秒，按时钟估算 46,508 毫秒。第二轮中 [434348,442023) 毫秒按 PTS 核实双轨缺口 7,675 毫秒。闭合缺口并集 54,183 毫秒已包含该断点，实测全场丢失时长未知。音频登记并集 485,127 毫秒，视频 493,196 毫秒，录像覆盖中有 8,069 毫秒缺音频登记。不能据此推算漏录或语音缺失比例。

### 回放与关场复验

21:56:17 主线 `--service collector` 返回 0。使用 API 容器内的只读事务，按场次前缀、可见、自然、未退役、已确认关场和无回收计划筛选。核对 `playback_index`、`_status` 与片序后，对首片、跨轮前后及尾片运行 `_derive`，用 FFprobe 单线程读取临时 MP4 解码帧时间。子进程间持续检查全部账号保护。退出 0，核验前后登记摘要与索引一致，临时输出已释放。没有写入播放占用或调用真实平台，未验证产品页和浏览器交互。

| 场内区间，毫秒 | 视频帧 | 音频帧 |
| --- | ---: | ---: |
| 0 至 63000 | 1575 | 2953 |
| 360001 至 360320 | 7 | 15 |
| 406828 至 469024 | 1363 | 2554 |
| 529023 至 539704 | 267 | 499 |

片内双轨断点前 3 秒为视频 75 帧、音频 139 帧，末帧起点分别为 434308、434293 毫秒。断点内两轨帧起点均为 0 个。之后 3 秒为视频 75 帧、音频 141 帧，首帧起点分别为 442023、442027 毫秒。此样本给 AT-003 增加自然恢复与跨断点解码证据。仍有部分核验和双轨缺口，不计入 AT-001 的完整连续场次。

21:57:16 在 Scheduler 执行 `python -B -m finintel.recording.closeout_patrol --session d00eda60a183`，退出 0。登记音频均已建任务，转写、校对各 96 项成功。首轮尾音 SUPERSEDED，第二轮 CHECKED。整场总结 READY、可读，96 条引用，冻结 4 段材料缺口。本地 221 笔预留已结，未结及同音频多笔扣费均为 0。主题任务有 1 条已恢复的历史失败记录，清理保护仍检查本场全部任务。该结论不证明归档完整。副本原件、清单外末片和自动保护见[关场留存核对](../M1-05-release-20261229.md#首例异常关场)。

## 申明辉 B 站 d00eda60 的取流与封存复盘

### 补充诊断的开源对照

2026-12-29 在 GitHub 检索 `mediamtx in:name archived:false` 和 `streamlink in:name archived:false`。本场丢失了快速核验退回原件的具体错误。对照同一要求，媒体处理出错应能区分失败环节，日志不能带出命令、文件路径、媒体地址或异常正文，恢复时继续保留证据。

- MediaMTX [12 月 29 日的维护提交](https://github.com/bluenviron/mediamtx/commit/829d503d1419ccc69cc2473e8255241580420e65)涉及 32 位配置兼容。读了[录制循环](https://github.com/bluenviron/mediamtx/blob/829d503d1419ccc69cc2473e8255241580420e65/internal/recorder/recorder.go)、[单实例错误处理](https://github.com/bluenviron/mediamtx/blob/829d503d1419ccc69cc2473e8255241580420e65/internal/recorder/recorder_instance.go)和[模拟写入失败及重启的测试](https://github.com/bluenviron/mediamtx/blob/829d503d1419ccc69cc2473e8255241580420e65/internal/recorder/recorder_test.go)。Go 录制器在读流报错时记录错误，接着关闭实例，由外围负责重启。这里的故障发生在关场核验，已有原始输入和受保护的恢复逻辑，照搬重启会影响其他录制。错误正文也可能含路径。
- Streamlink [8.7.0，12 月 27 日发布提交](https://github.com/streamlink/streamlink/commit/ce38c8419c123822da67cd5c13b9f614a146526e)的[分片读取](https://github.com/streamlink/streamlink/blob/ce38c8419c123822da67cd5c13b9f614a146526e/src/streamlink/stream/segmented/segmented.py)在超时时记录等待信息。[分片表示](https://github.com/streamlink/streamlink/blob/ce38c8419c123822da67cd5c13b9f614a146526e/src/streamlink/stream/segmented/segment.py)和[测试](https://github.com/streamlink/streamlink/blob/ce38c8419c123822da67cd5c13b9f614a146526e/tests/stream/test_segmented.py)把原始地址排除在日志表示之外。其线程和队列服务于分片下载。本机沿用既有异步读写和核验进程，只借鉴在切换恢复路径前留痕与限制日志字段的思路。未引入服务、依赖或外部代码。

### 取流超时与双轨断点

本机 2026-12-29 北京时间。复查事发录制器 `a28314ac2600` 的部署源码及启动信息，14:24:03 启动，事故时重启数 0。通过 `docker logs --timestamps` 按 21:47:35 至 21:49:57 限时过滤录制器、媒体出口、Scheduler 和数据库日志。用 `BEGIN READ ONLY` 查询该场两轮运行、轮询及审计时间。首次查事件误用复数表名返回 3，改用 `audit_log` 后退出 0。保留固定事件、时间和数值，未保存地址、授权信息或 SQL 正文。

| 环节 | 现场证据 | 可以确定的范围 |
|---|---|---|
| 第一次超时 | 21:48:05.201684 末次交付，05.527417 报停滞，06.903 记录重连，06.939 出口记录连接中止 | 录制器发起重连在先。新连接暂估距上次读完标签 24.291 秒，至 24.399731 发现视频配置变化，距末次交付仅 19.198 秒。按墙钟和单调时钟在此期间无显著偏移估算，读完到交付至少等了约 5.09 秒 |
| 跨轮 | 21:48:45.713503 新轮首份输入。两轮 FLV 中 AAC 配置相同，AVC 配置不同 | 当时换线确实报视频配置变化，须重新建立解码上下文。交付间隔 40.512 秒和登记估算 46.508 秒分列 |
| 第二次超时 | 21:49:37.115206 报停滞，37.531 记录重连，37.557 出口记录连接中止，39.799560 读到新媒体 | 两个完整标签之间相隔 7715 毫秒，其中报停滞前约 5030 毫秒，恢复约 2685 毫秒。未发起预取。两次出口中止日志都在重连日志之后，不能据此认定平台先断开 |
| 同期负载 | 该窗口内已记录的同账号轮询均为 LIVE，耗时最高 7955 毫秒。第二次超时附近一轮耗时 5048 毫秒。数据库 7 次语句超时，Scheduler 有 8 次巡检未完成 | 支持本地处理延迟这一解释。缺少逐次守卫用时、收包缓存快照和独立上游录像，不能指定某条 SQL、磁盘或 CDN 为唯一原因 |

22:25:52 经主线 `scripts/check_live_recovery.py --service collector` 确认全部空闲。API 的只读挂载内通过 `python -B - d00eda60a183` 对该场执行一次性流式核对，退出 0。核验已关场、未退役、无计划、目录共享锁、分卷大小及完整输入摘要。逐个解析 FLV 标签长度、尾部长度、DTS、PTS 和关键帧，按 8 MiB 复查保护。首轮 25,898 个媒体标签，第二轮 8,995 个，均与交付计数一致。按轨道核对，未发现重复或倒退的时间戳。跨轮和轮内重连两侧各取至多 30 秒比较编码载荷，未发现完全相同的包。不能排除内容经过重新编码。

| 第二轮轨道 | FLV 断点前后 PTS，毫秒 | 换算到场内，毫秒 |
|---|---|---|
| 视频 | 447385 → 455100，后者为关键帧 | 434308 → 442023 |
| 音频 | 447370 → 455104 | 434293 → 442027 |

第二轮的 FLV 起点为 419905，场内起点为 406828。录像前一帧覆盖至 434348，音频空档覆盖了这段视频空档。交集为 [434348,442023)，共 7675 毫秒，与此前 MP4 解码结果一致。跳变在录制端落盘时已经存在。[续接逻辑](../../../backend/src/finintel/recording/flv_continuity.py)按本机接收间隔平移恢复流时间戳，原始分卷已带此平移。不能以此断言源端同样缺了 7675 毫秒，现有副本不能补出未收到的内容。

### 修复边界与验证

- 按部署源码分别导入事发版、[已发布的 9c3100d5](reconnect-20261229.md) 和本次诊断修复。用内存 StreamReader 连续放入 10 个时间戳递增的合成标签，前 9 个交付后推进单调时钟 0 或 5030 毫秒。无停顿时三版均交付第 10 包。停顿时旧版报超时，仍可完整读出缓冲中的第 10 包。已发版和本次修复在守卫通过后都交付该包。六组均符合预期，退出 0。已证明并修复本地处理跨过截止时间导致的误断路径，不能还原当时网络缓存内容。
- 本次增量仅修正失败路径的诊断缺失。[FLV 读取](../../../backend/src/finintel/recording/bili_trial.py)区分读前截止、读标签头和读剩余数据，记录是否已短读、上一轮本地等待及各轨距上次进展的时间。尚未收到该轨时从连接内读循环开始计时。[录制监管](../../../backend/src/finintel/recording/supervisor.py)和[异步封存](../../../backend/src/finintel/recording/deferred_archive.py)区分快速预约、TS 核验、同步封存和异步封存，保留异常类型和预约耗时。异常正文、文件路径、命令和媒体内容不入日志。未修改重连期限、授权检查、归档或回收条件。合入时尚未切换，后续已[单独发布](#取流和封存异常诊断发布)，不追写旧证据。
- 新增 8 项断点时钟、积压、半包及核验回退测试，补强两项 TS 回退断言。在独立工作树 backend 目录运行 `python -B -m pytest -p no:cacheprovider -q --tb=short --maxfail=3 tests/test_flv_reconnect_boundary.py tests/test_flv_continuity.py tests/test_bili_trial.py tests/test_input_reservation.py tests/test_recording_rolling.py::test_continuous_capture_survives_pending_spool_and_seals_video tests/test_input_recovery.py tests/test_archive_check.py`。主线门禁空闲，沙箱未允许 nice 降优先级。236 项通过，1 项因临时 Unix 套接字 bind 被拒退出 1。按原断言在沙箱外单跑 `tests/test_bili_trial.py::test_bili_auto_serial_connections`，1 项通过，退出 0。共 237 项无跳过。首次 Ruff 报两处组合断言，拆分后所改 6 个 Python 文件的 Ruff 格式、静态检查和 mypy 均退出 0。
- 合入阶段未执行数据库迁移或切换服务。回退本次诊断只需撤回对应日志与测试。真实验收按 AT-001、AT-003 继续等待独立应录依据和修复后的双平台自然样本。[留存与回收判断](../M1-05-release-20261229.md#首轮末片复核与清点更正)单列。

合入核对按主线 `b8679890` 和本次 9 个文件生成无凭据快照。运行 `scripts/validate_final_design.py`、`scripts/check_task_consistency.py --current` 和两项 `scripts/task_context.py` 均退出 0。任务、页面文档和 ADR 关联的 23 项脚本回归中 22 项通过，`test_real_register_and_two_way_query` 退出 1。在未应用本次补丁的同一主线上单跑也失败，原因为 `docs/adr/relations.md` 第 145 行的 ADR-336 使用了检查器不接受的关系类型。该系统设置决策由 M1-06 维护，本次未改其内容或放宽校验。

## 取流和封存异常诊断发布

2026-12-29 北京时间，`finintel-demo`。仅发布 `717b2aea` 的诊断。前一版 `9c3100d5` 已修复本地等待超过读期限时误断积压数据的路径。本次让下一次故障能够区分读前截止、读头、读剩余数据和各个封存阶段。没有调整重连策略、录制参数、回收许可或数据库。

| 交付范围 | 核对入口 | 样本与未测 | 验证 | 录制影响与回退 | 用量及下一步 |
|---|---|---|---|---|---|
| M1-02，Collector | 本机 Collector 日志、监控游标及按场次验收 | 6 个账号，25 次离线观测，暂无新版开播 | 候选包 74 项通过，断网容器验证读取和封存失败分支 | 切换时四类保护均为零，旧包可核对 | 开发用量不可见，待双平台自然实播和独立应录清单 |

### 发布检查与回退

- 发布锁占用时未操作。取得 `/private/tmp/finintel-demo-deploy.lock` 后按在用包 `settings-design-a8c74b75` 复核，保留其轮询与运行配置。只替换 `finintel/recording/` 下的 `bili_trial.py`、`supervisor.py`、`deferred_archive.py`。主机与容器内 344 个源码文件逐件对照，清单摘要前缀由 `f9ec1d7294a8` 变为 `baf28ab1fc00`。
- 准备时首次误在 Collector 核对 Scheduler 的回收许可，切换前中止，改在实际 Scheduler 容器核实。首次容器自检未接入标准输入，未得到完成标记，按失败处理。改用同一镜像 `docker run -i --pull=never --rm --network none --read-only`，只挂只读候选源码与接口契约，临时目录用内存盘。录制入口加载、5030 毫秒积压续读、标签头与剩余数据超时、模拟探测超时后的原件保留和日志脱敏检查均退出 0。
- 确认 Python 实际从候选包加载三份模块，再通过 `pytest.main` 执行 `-q --tb=short -p no:cacheprovider -o pythonpath= backend/tests/test_flv_reconnect_boundary.py backend/tests/test_input_reservation.py backend/tests/test_flv_continuity.py`。74 项通过，无跳过，退出 0。预加载 anyio 有一条断言重写警告。与合入前回归有重合，不累计计数。
- 在锁内以主线 `backend/.venv/bin/python -B scripts/check_live_recovery.py --service collector` 于 22:51:00、22:51:12 和 22:51:40 复查。两平台所有账号均无未结束会话、受保护游标、未结束录制或有效租约。切换前无在途授权及待封存项。使用已核对的 Compose 配置执行 `docker compose -p finintel-demo -f - up -d --no-deps --no-build --pull never --wait --wait-timeout 95 collector`，退出 0。
- 22:51:24.658 从 `b4a657f5eb8c` 切换为 `4757334966c0`。镜像、网络及除源码外的挂载不变。签收时 9 个服务健康，其他 8 个实例、启动时间、重启数和挂载均未变。6 个账号全部在新实例启动后刷新。22:53:42 Web 另行更新，22:59:28 复查录制器仍为签收实例，重启 0 次，9 个服务健康。
- 本机签收、清单与回退配置保存在 `data/releases/recording-diagnostics-717b2aea/`，不进版本库。未执行回退。如需回退，先重新取得发布锁、比对实际版本和四类保护，核对授权与封存均空闲。基线未变才可单独切回原 Collector。后续如有发布，在最新基线上仅撤回本次三个文件的诊断差异，再按同一门禁独立切换。

### 上线后的真实监控

22:56:11.895 至 22:56:28.125，从本机数据库读取 9 次监控游标快照，按账号和完成时间去重，未发起额外平台请求。账号绑定版本一致，均为 OFFLINE，有后续计划，无观测重叠、错误或新增录制。耗时从本轮探测开始算至完成，按毫秒取整，分位数取有序样本的向上取整位次。

| 平台 | 各账号观测次数 | 合计 | 探测耗时中位数 / P95 | 相邻完成间隔 |
|---|---|---|---|---|
| 抖音 | 4、4、4 | 12 | 495 / 846 毫秒 | 5454 至 5889 毫秒 |
| B 站 | 4、4、5 | 13 | 115 / 170 毫秒 | 5106 至 5191 毫秒 |

截至 22:59:28，`check_live_samples.snapshot` 按启动时间查询为 0 场，结果未截断。6 个账号均在近 30 秒成功刷新。未见新取流超时、上游重连或封存异常日志。AT-053、AT-054 仅补入后台离线观测，不能从中计算开播发现时延或证明直播连续性。本机另一套录制器的媒体和日志最新修改日期仍为 12 月 26 日，不能据此认定无漏录。AT-001、AT-003 保留独立应录对照、双平台连续实播、自然断流恢复与封存核验。申明辉 21:41 场次早于本版，仅计入[异常场次保护验证](../M1-05-release-20261229.md#诊断发布后的留存验证)。

交付核对使用 `320efc2b` 加本次四份文档生成无凭据快照。`scripts/validate_final_design.py`、`scripts/check_task_consistency.py --current`、`scripts/task_context.py M1-02` 和 `scripts/task_context.py M1-05` 均退出 0。两项任务仍为 `in_progress`，M1-05 正式前置 M1-02 未通过。

### M1-02 和 M1-05 主线合并后复核

2026-12-29 北京时间，主线 `cf99d8ee` 已包含诊断代码 `717b2aea` 和发布记录 `fe536183`。从该提交导出无凭据快照，上述设计、台账和两项任务检查均退出 0。运行 `python -B -m pytest -q --tb=short -p no:cacheprovider backend/tests/test_flv_reconnect_boundary.py backend/tests/test_flv_continuity.py backend/tests/test_input_reservation.py backend/tests/test_recording_rolling.py::test_continuous_capture_survives_pending_spool_and_seals_video scripts/test_live_recovery_check.py scripts/test_live_samples.py`，168 项通过，退出 0。与前述回归有重合。

23:07 持本机发布锁，用主线 `scripts/check_live_recovery.py` 分别检查 Collector 和 Scheduler，均无保护对象。录制器三个诊断模块与合并提交逐字节一致，容器内 344 个文件与发布清单一致，回退包摘要吻合。沿用已上线实例，未再次切换、迁移或回退。9 个实例健康，复核期间实例和挂载均未改变。6 个账号均为离线且近 30 秒成功刷新。新版尚无自然开播，Scheduler 拒绝回收写入，回收记录为零。两项正式验收状态不变。
