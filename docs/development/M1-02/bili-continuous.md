# M1-02 B 站同场持续录制

2026-12-18，用户授权原 B 站房间持续真实录至本场下播，零付费，不延续到下一场。依据 [ADR-065](../../adr/ADR-065.md) 和 ADR-016、026、032、064。

## 403 复核

本地 DouyinLiveRecorder 的 f731dd2 版本采用 MIT 许可，本次仅阅读对照，没有引入代码或依赖。

- main.py 第 900 行附近将配置的 B 站 Cookie 交给房间和播放信息查询。src/stream.py 的 get_bilibili_stream_url 将 Cookie 透传给 src/spider.py 的 get_bilibili_stream_data。后者在有 Cookie 时用于播放 API。
- main.py 的 get_record_headers 没有 B 站专用 Cookie 配置。FFmpeg 录制路径另设 User-Agent。未读取任何实际 Cookie、配置文件或签名 URL。
- FinIntel 在 auth/browser.py 的 play_status 恢复授权 BrowserContext 查询播放信息。auth/bili_media.py 直接请求官方签名媒体地址，只使用已核验房间来源、Origin、客户端标识及必要协议头，不转发平台登录凭证。旧请求的 403 发生在 CDN。复核同时更新了播放信息和媒体请求头，无法单独确定哪个因素导致差异。两次成功连接都没有给 CDN 增加 Cookie。

## 运行边界

仅在本机原演示环境的 Collector 和授权出口叠加本场配置。校验指定的已封存运行归属、最后登记偏移、会话、账号、房间和凭证。与上次停录之间的间隔标记为 WALL_CLOCK_ESTIMATE。旧录像和失败记录不覆盖。

单上游，FFmpeg 约 60 秒切 MKV、约 6 秒切 TS，按关键帧和实际 PTS 确定边界。录制协程独立于轮询。每约 2 秒复核授权与目标，约 5 秒续录制租约。已完成媒体后发生断流，仅在后续同场 LIVE 下允许最多 3 次重连。遇 403 停止并提示权限核查。预留 5 GiB 磁盘空间，每次运行的 TS 上限 8 GiB。停止进流后再进行封存。工作台的已登记录像时长和可回放区间不包含当前尚未完成的运行。

无数据库迁移。不要在运行中重建 Collector 或授权出口，避免截断未封存尾片。停止后移除本场覆盖配置并恢复普通监控，保留媒体、清单、时间空档和审计记录。未做平台下播、主动撤权或断网故障注入。

## 验证

- 变更文件包括 auth/bili_media.py、auth/gateway.py、collection/live_poll.py、collection/live_sessions.py、entrypoints/auth_collector.py、recording/bili_trial.py、recording/lease.py、recording/supervisor.py 和 tests/integration/test_bili_start.py。
- 基于 e78da62 和本轮文件的独立快照。临时 PG17 运行 `bash scripts/test_m1_pipeline.sh` 退出 0，64 项通过。先试录 20 秒后续录 74 秒合成 FLV，验证两段录像、停录时间空档与重复启动拒绝。
- `UV_OFFLINE=1 npm_config_offline=true VITEST_MAX_WORKERS=3 make check` 首轮后端 374 项通过、111 项跳过，前端 116 项通过。设计检查因 ADR-065 状态行格式退出 1，已修正。
- 本机原演示环境以 data/releases/bili-continuous/collector.yaml 和 current.yaml 固定后端版本及作用范围。第 4 次运行在 40 秒和 129 秒时均为 RECORDING，数据库受租约保护的进度从 30066 ms 增至 120066 ms。后者已有 3 个 MKV、22 个 TS、4 个进度清单。首个关闭的 MKV 用 ffprobe 检查得 60.066 秒、H.264 1280×720、AAC 48 kHz，ffmpeg -xerror 全部解码退出 0。7 个服务健康，付费开关关闭。未确认本场下播或最终封存。
- 在 72e6082 加本轮文件的独立快照重跑上述 make check，退出 0。后端 374 项通过、111 项跳过，前端 118 项通过，构建、类型、设计、契约检查均通过。运行第 172 秒时，前两段的 CSV 范围依次为 0～60.066 秒、60.066～120.066 秒。

## 本场下播和最终封存验收

2026-12-18 在部署的 919945f 上观察到自然下播。未手动改库、停止进程或制造断流。第 4 次运行从 RECORDING 自动转到 STOPPED。平台连续 OFFLINE，经 SUSPECT_END 后在停录约 153 秒时自动 CLOSED，产生唯一 live.ended，已无有效录制租约。

| 运行 | 录像片 | 实录毫秒 | 结果 |
| --- | ---: | ---: | --- |
| 第 3 次试录 | 1 | 20066 | STOPPED |
| 第 4 次持续录制 | 10 | 564066 | STOPPED，94 个 TS，末片 24 秒 |
| 合计 | 11 | 584132 | 与下播事件、回放范围一致 |

第 1、2 次失败记录保留。第 3、4 次之间的 502964 毫秒为按本地时钟估算的停录空档，已登记为 CAPTURE_PAUSE，没有计入实录时长。本场未出现需要重连的实际断流。

通过 API 容器执行 `docker exec -i finintel-demo-api-1 python - <会话UUID> < backend/src/finintel/recording/archive_check.py`（用实际参数替换占位符）。下播待确认时退出 2，关场后退出 0。只读检查指定 B 站会话、续录链、事件、时间轴、清单及 TS 摘要，按登记摘要校验 MKV，逐片派生临时 MP4 并以 FFmpeg -xerror 完整解码两轨。失败退出 1。仅适用于 ADR-065 先试录再同场续录的验收，在媒体保留期内执行。

`cd backend && .venv/bin/python -m pytest -q tests/test_archive_check.py` 退出 0，5 项通过，覆盖空档计时、缺失或重复事件、错误时长、范围重叠、缺片和未关闭范围。无迁移。回退可撤销核验工具和测试，保留已封存媒体及记录，不恢复本场授权。下一步用离线故障注入验证重连上限及下播竞态，真实断流重连仍待有授权的场次验证。

在 919945f 加本轮工具和测试的独立快照中运行 `UV_OFFLINE=1 npm_config_offline=true VITEST_MAX_WORKERS=3 make check` 退出 0。后端 379 通过、111 跳过，前端 118 通过，类型、构建、契约及设计检查通过。合入本场进度后又单独运行 `cd backend && .venv/bin/python ../scripts/validate_final_design.py` 通过。

## 指定场次直接持续录制及断流恢复

2026-12-18，M1-02 P0，覆盖 AT-001 和 AT-003 的单场离线路径，保留 243758e 的断流与停录空档分类。上文所述实际录制仅验证了先试录后续录。新能力默认关闭，未给新的房间或场次开录。

- 在已有单场授权和录制开关的前提下，按 ADR-065 为 Collector 和授权出口同时指定与 BILI_TRIAL_SESSION 同值的 BILI_CONTINUOUS_SESSION，允许已建立且尚无录制的会话在下一次核验 LIVE 后直接持续录制。无此配置时保留原短试录。已封存试录的续录仍走 BILI_CONTINUE_FROM。服务重启不能重复消费首录机会。
- 录制独立于状态轮询。首录和重连均保留游标归属。断流停止进流，等待 FFmpeg 正常退出和封存完成。后续同场新 LIVE 观测才能触发下一次取流，并在取流前后核对账号、绑定、授权和租约。五分钟内最多重连三次，等待期间仍遵守共享轮询频率与冷却。录制时间不包含断流缺口。跨场、授权变更、拒绝访问、明确下播和人工停录均不自动续录。
- 变更涉及 auth/bili_media.py、auth/gateway.py、entrypoints/auth_collector.py、collection/live_sessions.py、recording/bili_trial.py、recording/supervisor.py、test_bili_trial.py 和 integration/test_bili_start.py。无数据库迁移，按 ADR-065 回退。
- 临时 PG17、受控本地套接字、合成 FLV 及 FFmpeg。用 `bash scripts/test_m1_pipeline.sh` 验证 70 项通过。叠加 b08ce75 后在同样的临时库脚本中单独运行 `python -m pytest -q --tb=short -m integration tests/integration/test_bili_start.py`，16 项通过，均退出 0。覆盖首录超过 20 秒、并发触发、过时观测、凭证更换、超时、下播竞态、403 停止。连续四次进流仅生成四次封存，回放核验识别三个 DISCONNECT，随后连续 OFFLINE 120 秒只产生一次下播事件。
- 尚未验收新方式对真实平台的首次持续录制和实际网络断流恢复。已有真实录像中的 CAPTURE_PAUSE 不作为断流证据。后续在另有单场授权且实际发生断流时复核恢复链和播放器跨片效果。
- `UV_OFFLINE=1 npm_config_offline=true VITEST_MAX_WORKERS=3 make check` 首轮因 ADR-066 缺少标准索引行和状态退出 2。在 b08ce75、本轮变更和 3e3590f 中的 ADR-066 格式修正组成的独立快照重跑，退出 0。后端 392 通过、117 跳过，前端 121 通过，类型、构建、契约和设计检查通过。临时 PG17 套件第二轮同样 70 项通过。

## 原房间下一场预留

2026-12-18，仅原 B 站房间的下一场，零付费。以已下播的上一场为依据，首次核验 LIVE 后在正常建场事务中使用预留 ID。配置由 Collector 的 BILI_NEXT_AFTER 和 BILI_NEXT_REVISION 以及两端一致的单场持续录制范围组成，不在仓库中保存房间或场次标识。其他部署不得在验收期间移除本场覆盖配置或重建录制进程。

- 变更包括 collection/bili_next.py、collection/live_poll.py、collection/live_sessions.py、entrypoints/auth_collector.py、recording/bili_watch.py 及 integration/test_bili_monitor.py。
- 独立快照中沿用 scripts/test_m1_pipeline.sh 的临时 PG17 初始化和清理，运行 `python -m pytest -q --tb=short -m integration tests/integration/test_bili_monitor.py tests/integration/test_bili_start.py` 退出 0，20 项通过。对 src 和 test_bili_monitor.py 运行 Ruff check、format --check 和 mypy 均退出 0。包含预留、换绑、错过目标场次、后续场次不继承、三次重连及拒绝访问。合成响应不作为真实平台验收。
- 独立只读任务 `python -m finintel.recording.bili_watch` 每 30 秒读取本地状态，等关场后执行 archive_check 的严格断流检查。退出 0 代表封存及断流续录链核验通过，3 代表封存通过但无断流样本，1 代表未通过。未开播时没有媒体，不能宣称已验收。

### 2026-12-18 12:04 本机部署复核

- 已部署 de6d57f。finintel-demo 的 Collector 和 auth-egress 使用 data/releases/de6d57f/collector.yaml 与 next.yaml。Compose config --quiet、up -d --no-deps --no-build --pull never --wait --wait-timeout 100 auth-egress collector 均退出 0。设计检查 validate_final_design.py 退出 0。
- 已验证两端单场范围一致、媒体套接字就绪、付费关闭、七个常驻服务健康。独立容器 finintel-bili-audit-de6d57f 正在 WAITING，媒体挂载只读。它是本次一次性任务，Docker 重启后需复核进程状态。服务重建前须检查本场配置和在途录制，避免漏录或截断。
- 原场已 CLOSED，部署后连续轮询 OFFLINE，后继场次为零。当前仅完成部署和待命检查，未开始新场取流。下播后按任务日志及退出码核对验收结论，未发生真实断流时保留该项待验。

### 本场 HTTP 302 修复和持续录制复核

2026-12-18 12:59:38（北京时间）预留场次首录收到 HTTP 302，旧出口未处理跳转，Collector 报 IncompleteReadError，未启动 FFmpeg，未保存录像。用户授权原房间本场重新取流，零付费，录至下播，不延续。旧失败保留。

- 995b045 修改 auth/bili_media.py、recording/bili_trial.py、recording/lease.py、test_bili_trial.py、integration/test_bili_start.py 及 ADR-065。最多三次 302，逐跳重新核验，拒绝越界和签名继承。复核仅指向同场未启动媒体的失败。首次成功后只可按原断流规则继续。无迁移。
- 独立快照 `python -m pytest -q tests/test_bili_trial.py` 19 项通过。沿用 scripts/test_m1_pipeline.sh 临时 PG17 初始化，`python -m pytest -q --tb=short -m integration tests/integration/test_bili_monitor.py tests/integration/test_bili_start.py` 20 项通过，包含复核后首次持续录制和三次断流恢复。修正测试变量类型冲突后 mypy、Ruff check 和集成重测退出 0。
- 本机演示环境使用 data/releases/995b045/collector.yaml 和 current.yaml，仅更新授权出口和 Collector。Compose config --quiet 及 up --wait 均退出 0。已移除下一场预留并验证付费关闭。录制未结束前不能重建两个进流服务。
- 本次运行第 68 秒已登记 60066 毫秒滚动进度，2 个 MKV、12 个 TS、2 个滚动清单。首个已关闭片 ffprobe 得 60.066 秒、H.264 1280×720、AAC 48 kHz，FFmpeg -xerror 解码双轨退出 0。重新取流已成功，日志未证明本次请求也经过 302。录制启动前的缺失内容未补录，首录失败后的人工复核不作自然断流验收。原只读验收任务已观察到 ACTIVE/RECORDING，待自然下播后核验。
- 独立快照执行 `UV_OFFLINE=1 npm_config_offline=true VITEST_MAX_WORKERS=3 make check`。首轮退出 2，直播查询测试缺 creator_name 和 avatar_account_id。995b045 加并行提交 4115074 中的 test_recording_read.py 及本场进度记录后重跑，退出 0。后端 398 项通过、122 项跳过，前端 136 项通过，构建、契约和设计检查通过。实际运行第 223 秒滚动进度已增至 210066 毫秒。

### 本场录制停止与封存结果（北京时间）

| 运行 | 开始 | 停止 | 片数 | 实录毫秒 | 状态 |
| --- | --- | --- | ---: | ---: | --- |
| 1 | 12:59:38 | 12:59:38 | 0 | 0 | HTTP 302，未启动 FFmpeg |
| 2 | 13:10:48 | 13:28:52 | 19 | 1080599 | 复核后录制，STOPPED |
| 3 | 13:35:20 | 14:29:28 | 55 | 3244899 | 同场人工续录，STOPPED |
| 4 | 14:31:22 | 14:34:22 | 4 | 183799 | 明确停录，STOPPED |

第 2、3 次停止时出口均出现 ConnectionResetError，仍有同场 LIVE 观测，旧 Collector 未自动恢复。仅凭出口日志无法判断断开方向和触发条件。确认原凭证有效、同场 LIVE、无人工停止、前次已封存后，分别从最新运行恢复，保留原出口和顺序连接总上限。两次均属人工恢复，空档 CAPTURE_PAUSE 分别估算为 387377 和 113893 毫秒。不将其记为自动重连。第 4 次启动前，已在无录制进程时将 Collector 切换至包含 995b045 的 02229e4，以便记录后续中断原因和处理短暂核验异常。切换后没有新的自动重连样本。

14:34:20 本地 recording.stop_requested，14:34:22 第 4 次运行停止，随后出现 account.unlinked、creator.archived 和 live.monitor_interrupted。会话 INTERRUPTED，平台状态 UNKNOWN。没有 live.ended 事件。原严格自然下播任务按预期退出 1。未重新启用账号。核对无在录任务后移除本场覆盖配置，Collector、授权出口恢复 02229e4 普通监听，Compose up --wait 退出 0。7 个常驻服务健康，录制和付费关闭，两端均未保留本场或下场范围。

通过独立只读 API 容器执行人工中断核验，退出 0。确认终态、明确停录、无有效录制租约、无下播事件，使用 playback_index、check_reconnections 和 check_run 比对每个已封存运行的清单、音频源摘要、录像摘要、起止范围和空档。78 片全部成功派生临时 MP4 并以 FFmpeg -xerror 完整解码音视频，共 4509297 毫秒。覆盖范围不包含首录失败至复核开录前的内容或两次停录空档。仅人工停录封存通过，自然下播和真实自动重连未通过本场验收。
