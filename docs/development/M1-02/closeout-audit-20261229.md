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
