# M1-02 录制稳定性、抖音链路与关场自动验收

2026-12-18。范围为 AT-001～003、AT-012、AT-018、AT-044～045、AT-053～054、CAP-02～04、CAP-06、UI-006 的部分证据。沿用 ADR-029、030、057、074、076、077、080、082、084。无新平台请求，无付费、迁移、监控开关或自动录制策略变化。

## 隔离稳定性测试

在仓库根目录执行下列命令。使用本机已有镜像、随机回环端口、一次性 PG17、独立内存盘和合成媒体。故障仅注入新建测试容器。所有命令退出 0。

| 命令 | 结果 |
|---|---|
| `bash scripts/test_m1_pipeline.sh --soak-check` | 五路各 1800 秒加速供流，实际并发重叠 302.806 秒，150 次采样，至少 60 次不同心跳。150 个独立 MKV 全部核验，五路 FFmpeg 采样 RSS 合计峰值 312078336 字节，盘占用 291110912 字节，录完释放预留。 |
| `bash scripts/test_m1_pipeline.sh --auto-restart` | 有已关闭片后强制终止测试容器，重启后按租约接管，保留旧尾片，缺口 60064～113190 毫秒，恢复后解码通过。 |
| `bash scripts/test_m1_pipeline.sh --storage-check` | 限容盘压力中断、拒绝新增、损坏与无摘要尾片复核、释放后开录通过。另跑 30 分钟加速媒体，300 个 TS、30 个 MKV，终点 1800064 毫秒。 |
| `bash scripts/test_m1_pipeline.sh --volume-check` | 五进程跨目录抢占同卷余量，两路准入封存、三路拒绝，数据库仅两条运行记录，另一文件系统独立准入。 |
| `bash scripts/test_m1_pipeline.sh` | 最终 107 项临时 PG17 集成测试通过。 |

## 抖音复查

- 按数字 UID 检查直播，只有确认 LIVE 后才使用本场标识解析和核验绑定。授权页面 web/enter 响应需匹配长期房间、主播与本次场次。取流前重新核验新鲜状态和租约。专用套接字沿用官方 HTTPS FLV 约束，不改变登录、本人验证或访问权限。
- 新增离线用例验证失效候选和错误域名跳过、合法同站绝对路径及官方跨域跳转、不带旧签名、降级和非 FLV 拒绝。抖音继续拒绝仅替换查询串、同目录裸文件名等未获批准的跳转。B 站特有的备用接口和放宽后的路径规则不延用至抖音。
- 临时库使用模拟授权、合成 FLV、真实套接字及 FFmpeg。覆盖两场自动开录、分片、封存、下播事件和派生回放，以及 503、404、拒绝跳转、权限拒绝、重试封顶、进程异常、孤儿接管及其后网络故障。第二场在独立临时目录损坏一个样本，确认验收失败。未修改任何历史媒体。抖音实播、真实 CDN 与自然触发本人验证仍待验收。
- 在 backend 运行 `.venv/bin/pytest -q tests/test_{bili*,config,auto_capture,recording*,tail*,archive_check,live_maintenance,room_binding}.py --tb=short`，首次沙箱禁止 Unix 套接字，按权限重跑最终 330 项通过，退出 0。Starlette TestClient 存在既有弃用警告。对本轮六个 Python 文件执行 `.venv/bin/ruff check`、`.venv/bin/ruff format --check` 和 `PYTHONPATH=tests/integration MYPYPATH=tests/integration .venv/bin/mypy`，均退出 0。

### 2026-12-19 抖音真实开播首测

- 上海时间 00:37:00 和 00:37:34 监控识别 LIVE 并自动建场。00:38:05 检测 OFFLINE，00:38:41 恢复 LIVE，同一场从 ACTIVE 进入 SUSPECT_END 后回到 ACTIVE。授权仍为 VALID。
- 截至 00:39:12，使用观察容器的只读事务复核会话、录制运行和租约。唯一一次运行耗时 15.576 秒，FAILED / PRECHECK。采集器脱敏日志为 OSError，未标记媒体请求，无 FFmpeg 进程标记、有效租约和可播放录像。Chrome 实查详情提示「直播中但未录制，录制启动检查未通过」和「暂无可播放的本地视频」。AT-001 本次未通过，未验证直播播放、计时、回看或 AT-018 本人验证恢复。
- 运行容器的抖音会话、取流和重试代码摘要与仓库一致。耗时符合授权直播页等待 web/enter 的 15 秒窗口，现有证据不能区分导航超时、请求未发出或响应不符合条件。未进入媒体请求阶段，同场未触发媒体网络重试。下一步应在授权会话内区分各阶段并记录脱敏失败分类，不记录请求地址、签名、凭据或响应正文。

## 一次性关场验收

独立的 `deploy/recording-acceptance.compose.yaml` 使用只读源码快照、媒体目录和应用数据库凭据引用，只连接内部数据库网络。无开放端口、平台凭据、采集套接字或模型配置。查询事务只读，每个容器最多 1 个数据库连接、0.75 核和 640 MiB，派生文件在独立 tmpfs。部署前核验镜像、源文件和 Compose 摘要、网络 internal 及挂载模式。

- `python -m finintel.recording.acceptance --since <带时区起点>` 每 30 秒读一次数据库，选择起点后第一场，以创建时间及场次 ID 确定顺序，同场等待关场。任一有效录制租约存在时等待。只在状态改变时输出。不会启动、暂停或重试录制。首次终局后退出，保留任务日志。也可用 `--session <UUID>` 复核指定场次。
- 统计运行次数、允许公开的异常原因、人工介入标记、录像数、自动衔接次数与时长、保留的各处缺口。覆盖率按已登记可播放片段毫秒之和除以回放轴末端计算，包含缺口的分母从会话偏移零开始。无法推断主播实际开播前后的缺失。空轴、片段不可用、未闭合或范围冲突时不报有效覆盖率。无录像、下播异常、清单不符、摘要不符、解码失败或复核前后索引变化均不算通过。
- 复用 archive_check 核验下播及补登事件、运行衔接、清单、时间轴、摘要，逐片派生 MP4 并用 FFmpeg 完整解码音视频。退出 0 的 ARCHIVE_DECODED 仅说明归档及解码通过，仍须看人工介入与缺口，不能作为全自动、全程无中断、WebUI 或移动真机验收结论。退出 1 表示未通过，指定场次仍在录制或资源忙时退出 2。
- `--observe` 在另一只读容器内每分钟记录一次监控成功时间超过 75 秒或无成功记录的账号数、在录数、有效租约、缺租约及重复运行、媒体盘余量。72 小时后汇总异常、恢复和采样中断。时钟模拟覆盖 4321 次采样和数据库短暂异常。真实观察须待完整窗口结束后核对日志。休眠或重启影响样本连续性。观察到异常需检查具体原因，不能直接认定为漏录。无主动压力，不代替 M5-03 的 NFR-05 连续负载验收。

## 本次部署和回退

2026-12-18 23:15:46（上海）按正式 Git 源码和本轮变更制作单独快照 `data/releases/acceptance-xbKMSI`，包含 190 个源码文件和 1 个 Compose 文件，逐文件校验摘要。仅复用本机已有的播放镜像。首个历史样本试跑快照另存，正式快照增加 72 小时观察入口。容器均无自动重启。验收起点在快照目录的 `armed-at.txt`，若 Docker 中断，先核对原目标与已有报告，不得把不连续的时段合并为一次完整长测。

- 单独指定该目录的源码、媒体、应用数据库凭据路径、现有内部数据库网络、镜像与 UTC 起点。核对 `docker compose -f recording-acceptance.compose.yaml config --quiet`、运行镜像 ID、数据库网络隔离、单次只读事务与样本，再以独立项目执行 `docker compose -f recording-acceptance.compose.yaml run -d --no-deps --name finintel-m102-observe-xbk audit --observe` 和 `docker compose -f recording-acceptance.compose.yaml run -d --no-deps --name finintel-m102-next-xbk audit`。退出 0。首条采样启用 1 路，超时、运行和租约均为 0。下一场任务输出 WAITING。
- 查看 `docker logs --tail 3 finintel-m102-observe-xbk` 和 `docker logs --tail 5 finintel-m102-next-xbk`，终局后核对容器退出码。输出仅保存在本机容器日志中。回退时仅停止上述两个独立容器，保留报告与所有媒体。无须切换业务 Compose、重启服务或还原数据库。

### 发布核对

- 源码提交 `1213f37`。独立快照运行 `backend/.venv/bin/python scripts/validate_final_design.py` 退出 0。快照 backend/src 与已部署独立容器源码逐文件相同，Compose 文件一致，原业务服务未重建。
- 首三次采样 0、60、120 秒启用监控 1 路，无过期、无录制租约冲突。下一场验收仍为 WAITING。旧场回放试跑与正式部署共用同一套指标、事件和媒体核验代码。
- 重新读取历史目录下独立清单，按运行和片序复算 72 个 MKV 与 72 个 MP4 的 SHA-256，144 项匹配。原片、独立副本和检测开关未改动。
- 对已关场的 20:44 B 站样本运行独立容器的 `--session` 验收，退出 0，ARCHIVE_DECODED。5 次运行中有 4 次产出录像，共 72 段完成派生和双轨完整解码。实录 4238389 毫秒，回放轴长 4931850 毫秒，索引覆盖率 85.9391%。28 处可衔接间隔合计 46 毫秒，另保留 2 处断流、1 处暂停与 7 处较长 PTS 缺口。报告识别到人工介入，运行原因包含 2 次 SpoolTimelineError、1 次 RecorderProcessFailed、1 次 PRECHECK 和 1 次 STREAM_ENDED。本次没有触发新的真实开播或再做前端交互。

## 2026-12-19 跨日实录与回放复核

- 上海时间 12 月 18 日 23:47:43 发现开播，12 月 19 日 00:06:19 自然停录，00:08:24 确认下播。B 站一次运行，结束原因为 STREAM_ENDED。无人工续录、重连或遗留录制租约。监控继续运行。
- 对只读清单复算 19 个 MKV 的 SHA-256，全部匹配，共 897148176 字节。上述独立任务 `docker wait finintel-m102-next-xbk` 返回 0，容器日志为 ARCHIVE_DECODED。19 段完成双轨解码，回放轴 0～1121962 毫秒，索引内视频覆盖率 100%，无需拼接补偿，未登记缺口。仅证明本地录制范围内的连续性，无法据此判断平台开播到首次取流之间的内容。
- 发布计时修复前，使用已登录 Chrome 实测本场详情，等待下播确认自动变为已结束，显示已录 00:18:41。抽查开场、跨 62999 和 900041 毫秒边界、午夜附近的 735 秒定位与最后 5 秒，播放器正常前进并自然结束于 1121962 毫秒。浏览器抽查与全量文件解码分开记录。

### UI-006 计时修复与发布

- 沿用 ADR-081。原实现的提前轮询会推迟下一秒，批量确认则直接跳到新值。列表与详情共用单调时钟，保留下次走时的截止时间，按误差在 900～1100 毫秒间调整步长，每次最多增加一秒。每个新估值仍最多推算 10 秒，最多领先确认值 35 秒。悬浮说明直接展示确认值，心跳丢失停止推算，停录后采用登记值。
- 在 apps/web 执行 `pnpm exec vitest run src/pages/live/RecordingNotice.test.tsx`，旧实现 2 项失败，修复后 15 项通过。首次 lint 提示测试异步调用和可选链问题，修正后 `pnpm test && pnpm lint && pnpm format:check && pnpm build --outDir /private/tmp/finintel-clock.u7wnKq/dist` 退出 0，18 文件 217 项通过。Vite 有包体积提示。单测环境不支持的媒体方法未作为实播证据。
- 在 backend 执行 `PYTHONPATH=../apps/web/scripts uv run --offline --isolated --frozen --extra browser python -B /private/tmp/finintel-clock.u7wnKq/verify.py` 退出 0。临时脚本以沙箱 Chrome 和拦截的合成响应加载新构建，初值 198000 毫秒，第 5 秒确认值从 183000 跳到 212999，约 10 秒估值不变，随后恢复。6 次详情采样，前台 03:18～03:43 无漏秒，间隔 899～1058 毫秒，停录回到登记值 03:41。新计时待下次真实开播复核。
- 仅新增带哈希的资源并原子替换 Web 入口。本机 HTTP 检查入口、主包 index-Cb4SmI3y.js、HLS 和样式均返回 200，与构建逐字节一致。发布后 Chrome 新页复核本场已结束、已录和回放总长均为 00:18:41。回退可用临时目录中的 previous.html 原子恢复旧入口（index-DyciJ1Jb.js），保留两版资源。无迁移、服务重启或媒体修改。
- 本次发布前后 API 容器健康检查均异常，缺少 db_app 挂载文件。已登录页面可用，采集器正常，72 小时观察仍在运行。未改动凭据，须在服务重启前另行处理。

### ADR-085 抖音首录与恢复回归

- 首场最终 CLOSED，独立验收 NO_PLAYABLE_VIDEO，退出 1，录像数 0。旧版读取两种嵌套 FLV 的新增样本均以 FLV_UNAVAILABLE 失败。现场没有媒体请求，不能把样本问题认定为首场唯一原因。
- 2026-12-19 在 backend 的锁定离线环境运行 `uv run --offline --frozen --isolated --extra browser python -B -m pytest -q tests --ignore=tests/integration --tb=short`，555 项通过，已有 Starlette TestClient 弃用警告。变更的 10 个 Python 文件 Ruff、mypy 通过。最初普通虚拟环境缺 Playwright 类型，切换到 browser 依赖组并修正页面事件回调类型。
- 根目录 `bash scripts/test_m1_pipeline.sh` 退出 0，临时 PG17、合成平台和真实 FFmpeg 共 111 项通过，覆盖 B 站、抖音、同一 LIVE 不重试、后续观测恢复、预检四次封顶、错房拒绝、孤儿接管后再遇预检失败与缺口保留。
- backend 中用上述 uv 环境运行 `python -B ../scripts/m102_douyin_enter.py` 和 `PYTHONPATH=tests python ../scripts/m101_native_browser.py`，均退出 0。断网沙箱 Chrome 覆盖静态模块加载后 15.5 秒返回、无请求、无响应、错房、无效 JSON、403、429、503，并验证媒体和 POST 均未放行。原授权、本人验证交接与重定向联测通过。未人为触发平台验证，真实录制仍待开播。

### 2026-12-19 部署与回退核对

- 仅替换采集器线上源码中 auth/douyin_session.py、auth/poll_errors.py 与 recording 下的 douyin.py、bili_trial.py、retry.py、lease.py，目录 `data/releases/douyin085-dDrWCj/collector-src`。通过独立 Git 树与发布目录双向校验这六个文件的 SHA-256。关场核验另用包含新 archive_check.py 的独立只读源码。没有修改公开接口或迁移数据库。
- Compose config、一次性 collector 镜像预检通过，校验原镜像、数据库 m101_0004、82 张表、恢复标记和模拟取流。首次更新前无直播、录制、有效录制租约或待操作扫码。00:52:45 采集器就绪。并行持久化迁移期间，发现 API/Worker 已切换目录而采集器仍指向先前临时目录。两处各 2370 文件，总计各 9711366822 字节，期间未录制。未移动或删除媒体。
- 按本机 persistence-jVum5h 的 persist.env 和 stack.yaml（保留新版采集器源码、持久数据和凭据）复查，确认无活动直播、录制、租约和扫码，执行 `docker compose ... up -d --no-deps --no-build --pull never --wait --wait-timeout 95 collector`。本次发布仅切换采集器。最终 `config --format json | backend/.venv/bin/python scripts/check_local_mounts.py --running`、`python -m finintel.healthcheck --role collector --auth-channel` 退出 0。七项服务健康，确认采集器与 API 共用 data/finintel-demo/media，auto_record 开，付费关。回退使用同一持久化配置仅覆盖采集器 /app/src 为 review083final-jp0uwa1k/collector-src，在业务空闲时重新执行相同检查。
- 迁移后旧 72 小时观察不连续，新观察从 00:51:37 起算。切换时抖音授权曾为 UNKNOWN，00:54:37 观察到 1 路超时。00:55:08 与 00:55:39 抖音轮询均成功 OFFLINE，00:55:37 超时数归零。两平台凭据 VALID，唯一开启的直播监控仍为申明辉抖音，未切换平台。B 站离线回归通过，未新增真实 B 站场次。
- 新的独立只读验收容器 finintel-m102-douyin-085 仅等待 00:55 后申明辉抖音首场，沿用 deploy/recording-acceptance.compose.yaml 的隔离、资源和凭据约束。启动后 WAITING，关场后用 `docker logs --tail 6 finintel-m102-douyin-085` 核对。不能将就绪或离线测试计为真实录制通过。

### 2026-12-19 申明辉抖音 ADR-085 实播复验未通过

- 北京时间 01:02:51 自动建场，01:03:09 采集器在 web/enter 校验报 TARGET_MISMATCH。只读数据库核对授权有效、绑定已验证，直播期间监控与场次的房间、场次和绑定版本一致。仅一次预检，未请求媒体，无重试。Chrome 详情提示“直播中但未录制，录制启动检查未通过”和“暂无可播放的本地视频”。`docker logs --tail 4 finintel-m102-douyin-085` 和 `docker inspect` 确认 CLOSED、NO_PLAYABLE_VIDEO，验收容器退出 1，0 秒、0 分片。无法验收计时、直播播放、断流恢复或回放。
- 用 `backend/.venv/bin/python -B` 在内存对照 10 组离线样本，退出 0。以 POC-03 的 test_douyin_web.py 中 _live_response 为基础，补成功码、合法数字场次和测试 FLV。运行本机 DouyinLiveRecorder f731dd28 的 spider.py 网页响应解析片段、stream.py 选流和 main.py 选源函数，探测固定成功。对照 POC-03 解析、主播校验及场次判断和发布版 douyin_flv。没有调用真实平台或启动录制。
- 仅 data.user 提供正确 sec_uid 且房间无 owner 时，DouyinLiveRecorder 选出 FLV，POC 通过，发布版拒绝。两处一致或仅 owner 提供正确 sec_uid 时均通过。owner 身份冲突、user 身份冲突、双 ID 冲突、换场、长期房间不符及非直播状态在发布版都得到相同错误码。H.265 样本中 DouyinLiveRecorder 主流程选 HLS，发布版选 FLV。本场在选择协议前结束。历史证据没有保留本场各字段的校验结果，无法确认具体原因。未改动程序、部署或监控。

### 2026-12-19 ADR-086 回归和部署

- AT-054、056 与录制恢复。发布快照重跑上述 10 组对照。仅 data.user、仅 owner、两者一致均选出 FLV。两种身份冲突、双 ID 冲突、换场、房间不符和非直播均拒绝并区分原因。H.265 单源报 ENTER_HEVC_ONLY，有兼容备选时跳过 H.265。未开放 HLS、签名改写或额外域名。
- backend 中 `ruff check`、`ruff format --check` 检查 4 个变更文件，锁定环境 mypy 检查 10 个相关文件均退出 0。`PYTHONPATH=tests:tests/integration uv run --offline --frozen --isolated --extra browser python -B -m pytest -q tests --ignore=tests/integration --tb=short` 退出 0，576 项通过，1 条 Starlette 测试客户端弃用告警。相同环境运行 `python -B ../scripts/m102_douyin_enter.py`，断网浏览器 8 项通过，退出 0。
- 根目录 `bash scripts/test_m1_pipeline.sh` 退出 0，临时 PG17、假平台及真实 FFmpeg 共 113 项通过。覆盖仅 data.user 的录制与预检恢复、双身份冲突不发媒体请求、媒体 200 后截断首包等下一轮同场 LIVE 换至第二条 FLV、异常封存与 B 站回归。未以真实直播注入故障。
- 本机 finintel-demo 使用 [持久化配置](../M0-03/persistent-deployment.md)，在 stack.yaml 后叠加 `-f data/releases/douyin086-nxElpd/collector.yaml`。原采集器 187 个文件仅变更 recording/douyin.py 和 recording/bili_trial.py，逐文件核对 SHA-256。原镜像一次性预检验证 m101_0004 和合成样本通过。切换前活动直播、录制、租约、扫码均为零。01:17:39 执行 `up -d --no-deps --no-build --pull never --wait --wait-timeout 95 collector`，01:17:48 健康。七项服务健康，其他六项容器编号不变。授权通道 ready，持久化挂载核验退出 0。未改变数据库、媒体、凭据和监控选择。回退时先确认空闲，再移除新增覆盖参数，仅按同一持久化 stack.yaml 切回 douyin085-dDrWCj。
- 自动录制开启、付费关闭。两平台授权有效，启用监控仍为申明辉抖音，01:17:50 和 01:18:21 成功轮询 OFFLINE。独立只读关场验收沿用上版 audit-src，`docker logs --tail 4 finintel-m102-douyin-086` 返回 WAITING。尚无新版实录结果，M1-02 继续进行中。

### 2026-12-19 01:20 申明辉抖音实录与恢复

- 01:20:38 自动建场。01:20:57 主播、场次校验通过，取流前报 FLV_UNAVAILABLE。用户批准一次本场脱敏诊断。首次凭证复核与轮询并发，STALE 在请求直播页前终止。随后经受控会话完成唯一一次直播页检查，未拉取媒体。3 条直链与 3 个播放器候选均仅因 HTTP 协议被拒，升级 HTTPS 后均符合原校验。本次不保留地址和响应。
- 用户批准本场仅更新采集器并按原次数上限人工续录。ADR-087 回归 Ruff、mypy、578 项非集成、114 项 PG17 集成通过。01:26:41 再次核对本场为唯一直播、无有效录制或租约后，仅更新采集器到 douyin087-ykV53b，01:27:04 就绪。01:27:08 同场新 LIVE 触发一次人工复核，首次媒体连接成功。申明辉抖音详情显示录制中，直播跟随和后退回看播放位置前进。启动阶段看到顶部 0 后跳至 60 秒，之后可展开已确认时长，不计作计时完全通过。
- 01:28:43 第一次 SpoolTimelineError。登记 60007 毫秒视频，开头 389564 毫秒未录区间保留。01:29:18 新鲜 LIVE 自动续录，已重新收到媒体。01:30:30 第二次 SpoolTimelineError，未满一个闭合 MKV，无可信录像前缀可继续。01:33:39 关场。独立验收 finintel-m102-douyin-086 退出 1，CLOSED、CHECK_FAILED，最后一次运行无封存录像。WebUI 显示已结束、录制中断、已录 1 分钟。中断前的回看位置一度超过最终索引终点，退回已登记区间后点击播放，位置从 06:29 前进至 06:35。未把这场计为完整通过。
- 保留失败记录、清单和所有原片。仅用 CSV 列出的 13 和 9 个 TS 分段，按每个输入的起始时间分别用 FFmpeg concat 解复用器无转码导出两份独立 MP4。直接拼接 TS 字节的初次尝试报错，未采用。按 1/90000 视频时间基、passthrough 和 -xerror 全量解码双轨，退出 0 且无错误，包 DTS 严格递增、各轨 PTS 不重复。视频 1440 帧、79.862556 秒与 972 帧、54.010044 秒。第一份覆盖已登记的 1 分钟，不重复累计。两份本机临时副本不写入正式索引。

### ADR-088 真实分片重放与空闲部署

- 两组 TS 的 CSV 边界各为 73.979 → 73.976 秒和 48.126556 → 48.125 秒。FFprobe 均为 H.264、has_b_frames=2，DTS 严格递增，音频连续，第二组视频包未提供时长。原检查拒绝 B 帧正常的展示重排序。按新规则在本机与生产镜像内只读执行 aligned 和 _sealed，均通过，两组反向片序均拒绝，保留 55、54、54 毫秒正向间隔。原始时间戳未修改。
- backend 下 Ruff 检查 9 个文件、mypy 检查 13 个文件。锁定环境执行 `uv run --offline --frozen --isolated --extra browser python -B -m pytest -q tests --ignore=tests/integration --tb=short`，596 项通过，1 条测试客户端弃用告警。仓库根目录 `bash scripts/test_m1_pipeline.sh`，临时 PG17、合成平台与真实 FFmpeg 共 114 项通过。以上退出码均为 0。
- 关场后复核直播、运行、有效租约、扫码均为零。持久化 stack.yaml 后仅叠加 `-f data/releases/douyin088-87PHGk/collector.yaml`，不再加载人工复核参数。01:34:53 执行 `up -d --no-deps --no-build --pull never --wait --wait-timeout 95 collector`，01:35:11 就绪。七个服务健康，其余六个实例编号不变，持久挂载复核通过，双平台授权有效，监控选择不变。回退时空闲后仅把源码挂载切回 douyin087-ykV53b/collector-src，不复用其一次性环境参数。无迁移。新独立只读验收 finintel-m102-douyin-088 等待下一场，待复验 AT-054、实际连续录制、回看和正常关场。
- 追加离线验证。把两份已恢复 MP4 分别循环封装为 FLV 管道输入，在不同临时目录使用录制器的 FFmpeg 分段参数。首次测试驱动遗漏 begin_run，被会话代次校验正确拒绝。修正驱动后两组均通过 RollingIndex.checkpoint、_sealed 和 _prepare_manifest，退出 0。各生成 27 个 TS 和 3 个 MKV，末端分别为 159941 和 162143 毫秒。仅检验媒体边界与封存逻辑，未写入业务库或延长本场时长。

### 2026-12-19 01:41 申明辉抖音正常下播封存验收

- 01:41:22 自动建场及开录，首次 HTTPS 媒体连接成功。01:49:30 媒体流结束并封存，01:51:49 连续离线确认后场次 CLOSED。只读数据库核对 1 次运行、0 次重连、8 个已登记 MKV、76 个已关闭 TS、16 批音频及 manifest.json。原录像共 55585963 字节。
- `docker logs --tail 4 finintel-m102-douyin-088` 与容器退出码核对为 ARCHIVE_DECODED、退出 0。独立封存验收确认 454479 毫秒视频、454616 毫秒索引时间轴、99.9699% 覆盖率，无断流续录区间。逐个闭合 MKV 本地 FFprobe 检查双轨、首关键帧与包损坏标志，并以 FFmpeg `-xerror -map 0:v:0 -map 0:a:0 -fps_mode:v passthrough -enc_time_base:v 1/90000 -f null -` 解码八段，全部退出 0 且无错误。
- Chrome 实播验证直播跟随、回退回看、跨首段及后续录像边界和返回直播均可用。录制中顶部停在 04:07，随后跳至 04:24，实际媒体连续增长。下播后、关场确认前详情正确显示等待下播确认、已停止、媒体流已结束、已录 00:07:34。封存索引存在 34、33、33、33 毫秒四处 UNKNOWN/PTS 缺口，另有 4 毫秒自动衔接。实际回放抵达 120070 毫秒处停止，点击跳过缺口及播放后继续至 02:06。关场状态已由数据库和独立验收确认，应用更新中断了后续 Chrome 检查，未再次观察最终已结束徽标或自然播放到尾端。
- 本次真实自动录制及自然下播封存通过。顶部录制中计时与封存回放跨微小间隔仍需修复及复验。保留原文件，本轮只检查和更新验收证据。

### ADR-089 计时与归档回放修复

- 采用逐片发布的 TS 尾片进度校准估算，复用播放快照的尾片校验。批次确认、租约及状态门禁继续有效，进度失效冻结，恢复时逐秒推进。实测最大 34 毫秒 UNKNOWN/PTS 紧邻归档间隔自动衔接，明确断流和停录、墙钟估算及超限间隔仍提示。未调整索引和原始媒体时序。
- Web `pnpm exec vitest run --maxWorkers 4` 224 项通过，首次并发全套 PageHeader 超时一项，单独重跑 16 项通过，全套重跑通过。lint、format:check、TypeScript/Vite 构建通过。后端 `uv run --offline --frozen --isolated --extra browser python -B -m pytest -q tests --ignore=tests/integration --tb=short` 602 项通过，`bash scripts/test_m1_pipeline.sh` 114 项通过。合并共享尾片校验后再次执行 Ruff、mypy、录制前缀与验收统计 53 项，以及临时 PG17 定向计时投影 1 项，均退出 0。
- 08:09:06 首次部署通过，Chrome 打开本场已结束详情，已录 07:34。分别定位 118000、180000、300000、360000 毫秒并播放，实际播放位置越过四处原停顿边界 120104、182093、302105、362091，均未显示缺口。最后从 451000 毫秒播放至 454616 毫秒，播放器显示重新播放视频。不是从头连续播放的验收。
- 08:12:44 在无活动场次、租约、录制及扫码时完成共享校验合并后的 API 发布。持久化配置在原采集器 overlay 后叠加 `-f data/releases/ui089-final-P5qtA7/api.yaml`。API 与原生产快照仅 live_read.py 和 recording/live_hls.py 两处差异，Web 入口和静态资源来自 ui089-zXj6qs/web-new，旧 Web 入口与文件保留于 web-before。七个服务健康，其他六个容器编号不变。最终 API 只读复查 CLOSED、454479 毫秒、共享尾片校验及两平台轮询成功。回退可恢复原 API overlay 和 web-before/index.html，旧资源仍在，不迁移数据库。真实直播逐秒计时待下一场验证。

#### 最终构建与关场复验

- 代码提交 `c227b67`。缺少估算且批次确认值领先时，顶部也逐秒追至已确认位置。再次运行 `pnpm test`、`pnpm lint`、`pnpm format:check`、`pnpm build --outDir <临时目录>/dist`，224 项测试及检查构建退出 0。相同后端命令复跑非集成 602 项及临时 PG17 集成 114 项，Ruff 和 mypy 检查 5 个文件均通过。离线 Chrome 使用受控的 6 次详情响应，确认值批量更新且估算重复，03:56 至 04:20 共 25 次读数逐秒递增，停录显示 04:21。该项为合成轮询，实播待下一场。
- 最终静态包与前一版相比，仅 SessionInfo.tsx 的业务源码变化。已用 `data/releases/ui089-final-P5qtA7/web-final` 中的资源原子替换页面入口，保留旧资源和 `previous.html` 供回退。对本机、局域网入口和脚本、样式逐字节比对通过，API 健康正常。采集器容器未变，三路监控无超时。
- `deploy/recording-acceptance.compose.yaml` 的只读 audit 按场次运行，退出 0。ARCHIVE_DECODED，8 段视频共 454479 毫秒，时间轴 454616 毫秒，自动衔接 5 处合计 137 毫秒，保留缺口 0。未改动媒体或登记数据。
- Chrome 复验申明辉 01:41 抖音关场详情，已结束、已录 00:07:34。分别从第 118、180、240、300、360 秒播放，读到 125367、192673、243106、303115、363114 毫秒时均处于播放状态，无需跳过缺口。从第 451 秒播至 454616 毫秒，显示重新播放视频。浏览器按片界和片尾抽查，完整解码由独立验收完成。真实断流、录制暂停、手动停录、非 PTS 或超限间隔由回归测试确认仍停播并提示。

### 2026-12-19 抖音 CDN 与本场首段恢复（ADR-090～092）

- 08:22 场次的首轮及人工复核均未请求媒体。08:27 重新开播后，从已核验的受控页面确认 6 条 FLV 候选均属 pull-cold 节点。首版修复 `19592c8` 通过首跳，指定复核在 08:33:41 遇 302 OUTSIDE_DOMAIN。两场均已关闭，各 0 个登记片段，未补造时长。
- 按用户追加决定，`0593de8` 在 08:40:59 完成部署。抖音和 B 站仅共用主机格式、公网与 TLS 校验规则，平台分别从自己的受控来源和同一请求链取得地址。双平台分别验证 DNS、Host、Origin、Referer、TLS 对端和不继承签名。常态场次不使用合并的域名清单。出口和采集器切换前检查运行、有效租约和扫码，API、Web、数据库、调度、Worker 实例未变。旧场当时已经离线，未强制重开。
- 08:42:17 检测到新的申明辉抖音直播。首次尝试成功，首个 TS 为 H.264 480×854 和 AAC。08:43:26 在第 7、8 片的轻微重叠处发生 SpoolTimelineError，未到首个 MKV 封存边界。生产 FFprobe 复核两轨 PTS 连续，B 帧 DTS 步长 65 毫秒，比常规步长多 10 毫秒。原录制目录的 13 个文件已复制并逐个核对摘要。
- `8e8d838` 按单场批准修复边界及恢复。独立副本与隔离生产镜像均验证已关闭的 8 个 TS，完整解码重封装结果，视频 864 包、音频 1123 包逐一核对时间戳。排除空尾片。仅采集器在 08:51:11 切换完成，原未封存文件保持不变。新文件独立登记 48204 毫秒。08:51:31 同场第二次运行启动，偏移 554392 毫秒，缺口 506188 毫秒按墙钟估算。续录第一个 MKV 为 60114 毫秒，FFmpeg 双轨完整解码退出 0。08:53:21 API 返回 LIVE、RECORDING、已确认 138348 毫秒和恢复片 VIDEO。直播期间回放索引将未封存的跨运行间隔暂标 UNKNOWN，运行元数据为 DISCONNECT，关场需复核最终提示。局域网地址已变化，原地址超时，本机 127.0.0.1 健康检查 200，未验证本场浏览器计时。
- 测试在 backend 中执行 `uv run --offline --frozen --isolated --extra browser python -B -m pytest -q tests --ignore=tests/integration --tb=short`，三版依次 617、621、626 项通过，各有 1 条测试客户端弃用提示。在根目录执行 `bash scripts/test_m1_pipeline.sh`，临时 PG17 依次 114、115、115 项通过。Ruff、mypy、设计校验通过。强化平台隔离断言后 12 项通过，补充人工恢复标识后验收统计 20 项通过。以上最终命令均退出 0。
- 有效叠加顺序为持久化 stack.yaml、ui089-final-P5qtA7/api.yaml、recover092-VCvfRT/services.yaml、recover092-VCvfRT/review.yaml。一次性复核只匹配首轮中断编号，出现后继运行后失效，后续常态部署不再加载 review.yaml。空闲时可回退到 cdn091-LdfyWV/services.yaml，不加载其一次性参数。无数据库迁移，已登记媒体和原文件均保留。

### ADR-094 监听、首段自动恢复和存储保护

- 10:37～10:57 两路抖音监控间歇出现 ERROR，之前无详细分类。一条在自动退避后曾恢复，随后两路再次异常，一条四次失败后进入 PAUSED，抖音凭据状态 UNKNOWN。B 站继续取得 OFFLINE。已增加固定故障分类和身份复核受限状态的传播。
- 实际历史副本保留全部原文件，按当时数据库已公布的 5 个滚动 TS 及 1 个尾片，重封装 36213 毫秒、双轨逐包校验与完整解码通过，重复执行结果摘要一致。其余原始未公布片段仍保留，本次未重新登记历史运行。
- 隔离工作树执行最终后端锁定环境非集成测试 635 项通过，mypy 20 个文件、Ruff 及静态设计校验退出 0。临时 PG17 定向测试 4 项通过，覆盖首段已公布尾片恢复、运行终止或租约过期接管、重复登记、旧的滚动及崩溃测试。最初完整回归因并行负载发生两项时序失败，经顺序定向复跑通过。独立 `--auto-restart` 输出 PASS 且退出 0；`--storage-check` 打印 PASS 后因正式服务健康超时中止，未取得完整退出 0。最终全套 PG17 回归再次因主机负载导致正式健康超时而停止。未宣称完整通过。
- 宿主机媒体盘保留 5 GiB 余量，生产双输出合计 16 GiB 上限，恢复前检查剩余容量。宿主机硬配额和低负载下的最终全套集成回归待验证。无数据库迁移。
- 11:01:43 发布前七个服务正常，无活动场次、在录运行、有效租约或扫码。11:04:29 采集器快照 reliable094-NZICKu/collector-src 发布并通过持久挂载检查，原一次性人工复核参数未加载。其他六个容器编号一致。master 提交 e34c57e，发布文件与提交逐字节比对通过。前次 08:42 抖音原始录像目录与13个独立保护副本逐文件摘要一致。
- 11:05:23 通过原监控切换业务函数重新开启旧 PAUSED 的一个抖音账号，核对无活动场次或租约，其余监控选择保持。11:06:58 两路抖音成功 OFFLINE、凭据 VALID，三路无超时；11:07:52 一路再次 UNKNOWN/ERROR，凭据 UNKNOWN，另一抖音最近成功 11:07:09，B 站最近成功 11:07:40。新版诊断 SESSION_UNKNOWN 定位到官方身份核验阶段。间歇异常尚未稳定消除，用户选择稍后重新授权，保留当前部署。继续常规受控监控，不能判定真实稳定性通过。

### ADR-094 本轮提交验收（2026-12-19 12:10）

| 项目 | 验收结果 |
| --- | --- |
| 发布版本与持久挂载 | 通过。采集器挂载 reliable094-NZICKu/collector-src，七个常驻服务健康，无在录运行。 |
| 首段自动恢复与异常接管 | 离线及临时库通过。历史副本 6 个已公布 TS 重封装 36213 毫秒、重复执行摘要一致、两种异常接管路径通过。真实新场自动续录待验。 |
| 应用层存储保护 | 定向测试通过。宿主机硬配额、生产盘压力场景待验。 |
| 抖音监控 | 待验。两账号因 SESSION_UNKNOWN 连续四次失败进入 PAUSED，授权 UNKNOWN，最后一次成功为 11:14:55、11:15:09。按用户决定等待重新授权，保留新版部署。 |
| B 站监控 | 通过本轮只读复核，凭据 VALID，12:10:35 成功 OFFLINE。 |
| 全套回归 | 最终 635 项非集成、20 文件 mypy、Ruff 通过，临时 PG17 定向 4 项通过，最终全套 PG17 因资源竞争中止，待低负载复跑。 |

本轮提交部分验收，M1-02 保持 in_progress。独立的 72 小时观察仍在运行（当时约 11 小时 12 分钟，3 路监控中 2 路超时，无缺租约或重复运行）。本次仅更新验收和进度记录。

### ADR-093 直播标题、平台昵称及增量迁移

- 2026-12-19 用户批准剩余标题采集、昵称投影和增量迁移。临时 PG17 的 `bash scripts/test_m101_db.sh` 10 项通过，升降级及 Alembic check 成功。`pytest -q tests/test_recording_read.py tests/test_room_binding.py` 46 项通过。定向 Ruff、精确暂存树的设计、运行契约和正式 OpenAPI 检查退出 0。
- 发布前活动场次、录制、有效租约、运行任务和扫码均为零，已启用 B 站监控离线，抖音两路状态未知。暂停五个应用服务后生成私有备份 `data/releases/title093-dFvrk0/pre-m102_0001.dump`，校验 TOC、全量解码及 SHA-256。首次 Compose 命令不支持 `--no-build`，旧版服务已自动恢复，修正后 `migrate` 一次性入口成功升级至 `m102_0001`，保留 17 场次、197 媒体记录、17 内容和 19 账号。旧场次标题仍为空。
- 发布后旧恢复标记导致四个服务重启，再按正式 `recover` 入口更新标记，恢复统计全部为零，七个业务容器健康，API health 返回 `ok:m102_0001`。DB 和 Web 未重启，API、采集器、授权出口、任务服务保留各自现有挂载并更新相关源码。API 在正式库只读事务下核对 1 条可见直播列表及详情、3 路监控的标题、原账号昵称，均与保存资料一致。历史标题缺失，新场次的真实平台标题仍待自然开播核验。回退须同时核对源码、数据库版本和恢复标记，保留发布前代码及数据库备份，未经审核不执行降级。

### ADR-095 双平台身份自动复核发布与真实恢复

- 代码提交 `e2f0cad`。上海时间 12:52:26 Collector、12:53:13 API 依次就绪，分别挂载 `data/releases/identity095-wLME0f/{collector,api}-src`；Web 入口与同次发布的 `tree/apps/web/dist/index.html` 逐字节一致，数据库、Worker、调度器、Web 容器和授权出口的实例编号未变。发布前后媒体登记计数均为 197 个媒体对象、197 个片段和 35 条录制运行，七个常驻服务健康，无数据库迁移。
- 发布后两路已启用抖音监控仍间歇返回 `SESSION_UNKNOWN`，其中最后一次发生于 13:03:51。13:03:58 只读数据库采样显示抖音凭据为 `UNKNOWN`，两路监控为 `UNKNOWN`、原因为 `ERROR`、失败计数分别为 1 和 2，同时保留原凭证行及启用状态；B 站凭据为 `VALID` 并正常轮询。
- 13:04:13 抖音凭据在原凭证上自动复核回到 `VALID`，两路监控随后恢复为 `OFFLINE`，原因、诊断及失败计数清空。截至 13:06:38，三条已启用且房间绑定为 `VERIFIED` 的监控均为 `OFFLINE`：B 站及两路抖音最近成功时间为 13:06:26、13:06:35 和 13:06:11；无活动场次、在录运行或有效录制租约。该观察证明异常后能恢复轮询，不据此断言平台身份核验以后不再间歇返回未知。
- 线上入口及已发布脚本包含“重新检查连接”和 `/credentials/{platform}/recheck`；未登录探测由来源校验返回 403 `ORIGIN_REJECTED`，未触发平台请求。手动按钮交互仍以组件及临时 PG17 集成回归为验证依据，本轮没有已登录浏览器点击或真实扫码。

ADR-095 专项验收通过，M1-02 整体保持 `in_progress`。后续仍观察平台身份核验的间歇异常、下一场真实自动录制与长时稳定性。

### ADR-095 抖音身份复核漏响应修复（2026-12-19 14:02）

- 截图和 Collector 日志对应同一条链路：13:12:42 抖音凭据被一次复核写成 `UNKNOWN`，13:13:59 自动恢复 `VALID`；13:15:17 再次进入 `UNKNOWN`。修复前约每 1～3 分钟重复一次，网页显示“登录状态待确认”，两路抖音监控同时报 `SESSION_UNKNOWN`。原密文、启用状态和房间绑定未被清空。
- 仅记录固定分类后定位到问题发生在官网身份页：首页有时未在 15 秒观察窗内返回 `profile/self`，有时页面观察状态先失效。原代码仍有两次尝试的循环，但首次缺失会先抛出异常，循环无法继续；主动关闭页面又触发 `closed` 事件，覆盖了关闭前的真实页面状态，最终被压成 `response_missing`／`UNKNOWN`。单纯重建上下文不能消除漏响应，因此没有通过放宽凭证或持续重放业务请求来规避。
- `a91a2fa` 让身份复核从已保存凭证创建隔离浏览器上下文，普通直播读取继续复用；页面关闭前保存观察结果，用 `InvalidObservation` 携带固定原因，超时且未收到身份响应则保留 `NO_RESPONSE`，不再被本地关页改写。`75ee03d` 复用原有两次只读预算，对首次 `NO_RESPONSE` 或页面观察失效在同一次复核内再试一次；限频、本人验证、业务拒绝和明确的失效响应不重试。日志只输出固定状态码，不含 Cookie、账号或平台响应正文。
- 离线验证：`uv run --offline --frozen --isolated --extra browser python -B -m pytest -q tests --ignore=tests/integration --tb=short`，658 项通过；同环境定向 Ruff、格式与 mypy 5 个文件通过；`bash scripts/test_m101_db.sh` 使用临时 PG17 和合成凭证，10 项授权集成通过，升降级、Alembic check 与角色权限验证通过。未增加数据库迁移。
- 真实连续观察：隔离诊断先验证原规律，再验证重试路径。最终提交 `75ee03d` 的正式快照 `data/releases/identity096-final-hULbY7/collector-src` 于 13:59:48 启动；13:59:59 首次复核 `VALID`，14:01:16 首次首页未返回身份响应并记录 `douyin_identity stage=retry reason=no_response`，同轮 14:01:23 复核成功。此前等价的隔离运行从 13:45 至 13:59 还处理了 13:46:39、13:52:06、13:56:58 三次同类漏响应，均未再写入 `UNKNOWN` 或打断两路监控。
- 发布前后业务空闲：无活动场次、在录运行或有效录制租约。仅 Collector 容器重建一次，API、数据库、Worker、调度器、Web、授权出口的实例编号未变，七个常驻服务健康；Collector 角色与授权通道健康检查返回 `ready`。回退时在业务空闲后恢复 `identity095-wLME0f/collector-src`，无数据或迁移回滚。平台仍可能主动要求本人验证，届时继续按 ADR-053／ADR-095 保留凭证并暂停对应请求；本次不宣称永不触发平台验证或已完成 72 小时稳定性观察。

### B 站身份复核同类风险核对（2026-12-19 14:09）

- 核对确认 B 站存在同一类“单次临时失败即写未知”的窗口，但触发机制不同：B 站不等待首页自发身份 XHR，而是每次新建上下文直接导航官方 `x/web-interface/nav`；导航或解析一次失败就返回 `Verdict.UNKNOWN`，原代码没有同轮第二次只读尝试。改造前 Collector 日志曾多次记录 `identity_check platform=bilibili outcome=unknown`。
- `536b1ee` 把单轮最多两次只读尝试补到 `PlatformSessions.verify` 的 B 站分支：首次超时、传输异常或未知响应只重试一次，第二次仍失败才落库 `UNKNOWN`；明确失效、限频、本人验证和第二次结果不重试。`browser.py` 同时将浏览器不可用、首方响应不可用和来源不符归为固定诊断码，不记录平台正文或凭证。
- 离线验证：最终 HEAD 的后端全量非集成测试 662 项通过；定向 Ruff、格式和 mypy 6 个文件通过；`bash scripts/test_m101_db.sh` 的临时 PG17 授权集成 10 项通过。`9b5ba44` 追加断言：首次瞬时 `UNKNOWN` 后第二次成功时，数据库只收到一次 `VALID`，从未写入 `UNKNOWN`。未增加迁移。
- 14:04:49 发布 `identity097-final-XJ7zYm/collector-src`，仅重建 Collector，其余六个容器实例编号未变，七个常驻服务健康。B 站 14:04:51、14:06:11、14:07:13、14:08:15 自动复核均为 `VALID`，三路监控保持 `OFFLINE` 且失败计数为 0。本次观察窗口内未实际触发 B 站瞬时未知，因此真实重试命中仍待后续自然发生；单轮重试和“不写未知”由离线及临时 PG17 测试证明，不据此宣称平台永不返回异常。
- 回退时在业务空闲后恢复 `identity096-final-hULbY7/collector-src`，无数据或迁移影响。

### 抖音真实开播与重定向路径脱敏诊断（2026-12-19 14:37）

- 14:18:16 识别申明辉抖音开播并自动建场 `72bdb8e9-41ad-4fa4-9c0f-18acced32716`，平台标题为“牛栏山正在直播”。首轮自动运行 `f4a48f0d` 于 14:18:35 以 `PRECHECK / REDIRECT_REJECTED` 失败；旧出口日志记录 HTTP 302 `reason=PATH_OTHER`，未启动 FFmpeg、未登记媒体。
- 用户明确授权后，仅重建 Collector 加载首次失败运行的一次性复核参数。14:23:21 第二轮运行 `2b56df87` 通过新鲜 LIVE 和租约复核，记录 `reconnect_attempt=1`，于 14:23:48 以 `ENTER_NOT_SENT` 失败；14:23:56 系统按既有可重试规则自动启动第三轮 `4094d4b5`，于 14:24:14 再次以 `REDIRECT_REJECTED` 失败。本场共 3 次失败运行，均无有效租约或媒体文件；未进行第四次盲重试。
- 提交 `af36847` 只细分脱敏诊断，不放宽路径允许范围：新增 `PATH_DOT_INSIDE`、`PATH_TILDE`、`PATH_DOT_TILDE`、`PATH_DOT_EDGE`、`PATH_SUFFIX_CASE`、`PATH_CHARACTER`、`PATH_RELATIVE`，异常中只保留固定类别，不包含地址、路径或查询。定向 `pytest` 139 项通过；Ruff、格式和 mypy 通过。
- 14:32:25 出口切换为 `pathdiag-y7chFG/auth-egress-src`，该快照以当时线上 `cdn091` 源码为基础，仅替换 `finintel/auth/bili_media.py`；Collector 14:32:31 就绪，七个常驻服务健康。14:32:41 与 14:35:09 监控分别返回 OFFLINE，场次进入 `SUSPECT_END` 后未取得新鲜 LIVE 供第四次取流，因此本场没有新的细分日志。一次性复核参数已撤下，无数据库或媒体迁移。
- 截至 14:37:10 场次仍未关闭，只读观察器 `finintel-m102-next-t8SQpN` 保持运行并记录 3 次运行、2 次 REDIRECT_REJECTED 和 `manual_review=true`。下一步需在下一场自然开播时取得具体路径类别，再决定是否只允许确认安全的非保留字符；不得把本次诊断当作录制恢复。

### ADR-096～097 本地修复与空闲发布（2026-12-19 15:29）

- 真实场次 `299d1771-bd83-4290-8b5b-ac43855e40de` 首段在 5 分 00 秒后因 5 毫秒 TS 包装重叠与 B 帧展示节奏偏差 0.556 毫秒越过旧固定 5 毫秒界线，被误判 `SpoolTimelineError` 并自动恢复。新 `aligned()` 只读复核真实 `spool-000051.ts → spool-000052.ts` 返回 `True`，边界为 `(312129, 318120)`；PTS 使用有界帧时长容差最多 12 毫秒，DTS、音频、重放、顺序与网络校验不变。
- 第二段于 15:13:31 因到期身份复核两次临时失败落为 `UNKNOWN` 而以 `AUTH_UNKNOWN` 停止并封存。ADR-097 只允许已持有普通租约的在录流在 `PollTemporary/UNKNOWN` 时获得最多 120 秒独立只读宽限；数据库仍记真实 `UNKNOWN`，宽限不能换新租约、不能用于新开录或平台请求，明确失效、撤销、限流、验证和到期立即停止，后台恢复 `VALID` 后回到普通租约且不中断同一运行。
- 修复提交 `6cbeb42`。最终后端全量离线 677 项、前端全量 264 项、临时 PG17 授权与迁移 10 项、自动录制 30 项、时长投影 1 项通过；Ruff、格式、mypy、TypeScript、ESLint、Prettier、生成契约和 OpenAPI 校验通过。无数据库迁移。
- 发布前确认无活动场次、未结束运行和有效租约。API、Collector 从只读快照 `data/releases/finalfix-Y0i2WM/{api,collector}-src` 启动，Web 使用同提交独立构建并原子替换入口；数据库、Worker、调度器、授权出口实例未变。期间发现工作区旧 `apps/web/dist` 已不存在且旧 LAN 地址 `192.168.100.151` 不再绑定，发布后曾短暂不可用；随后恢复静态目录，以当前 LAN 地址 `192.168.3.14` 覆盖绑定并重建 API/Web，入口重新健康，同时把 `deploy/lan.compose.yaml` 改为可用 `FININTEL_LAN_IP` 配置。
- 15:29 最终七个常驻服务健康，本机与 `http://192.168.3.14:8080/` 均返回 200，Web 入口与本提交构建摘要相同。三条已启用监控凭据均 `VALID` 且 `OFFLINE`，无活动场次、在录运行或租约；历史场次仍为 12 个已登记视频、真实媒体 692577 毫秒、场次跨度 756088 毫秒。新页面在总览实际显示“已录 00:12:36”，证明新跨度字段已生效。
- 发布后 Collector 新进程尚无真实直播承载，ADR-097 真实宽限分支未被触发；下一场自然抖音开播用于复验正常越过历史 5 分钟边界、真实 `no_response` 时同运行宽限与恢复，以及自然下播后的最终封存。

### ADR-096 归档验收修复与发布后复验（2026-12-19 15:31）

- 真实场次于 15:23:03 关闭后，旧归档验收器因两项过时假设返回 `CHECK_FAILED`：封存成功后仍正常产生了链尾自动重试预检失败，而验收器要求最后运行必须已经封存；下播事件如实记录最终 `recording_state=FAILED`，验收器却只接受 `STOPPED`。其 `recorded_ms=692577` 与最终可播放视频总和一致，不是媒体时长错误。
- 提交 `ce2879b`。中间 `PRECHECK` 失败继续要求后继复核关系；对链尾失败调用既有 `automatic_retry` 核验其由前一条封存或失败运行按身份、代次、预算、时间窗和关联字段合法发起，且未启动媒体。下播事件接受唯一、已关闭的 `STOPPED` 或 `FAILED`，时长仍须与媒体严格相等。
- 最终后端全量离线 679 项、前端全量 264 项通过；归档定向 28 项、临时 PG17 时长投影 1 项、Ruff、mypy、格式、类型、生成契约和 OpenAPI 校验通过。无数据库迁移。
- 15:31:41 从 `data/releases/archivefix-eqLSW5/api-src` 仅重建 API；该快照继承 finalfix 的 API 源码并替换已提交的 `archive_check.py`，逐文件摘要一致，其余六个常驻容器未变，API `/healthz` 与七个服务健康。
- 使用部署快照的只读容器复验真实场次，退出 0：`ARCHIVE_DECODED`，2 次封存、12 片、692577 ms、时间轴 756088 ms、覆盖率 91.6001%、1 处 6 ms 自动衔接和断流区间 300135～363640 ms。新 Web 顶部实际显示“已录时长 00:12:36”，回放从 444136 前进到 446137 ms，`readyState=4` 且无错误。
- ADR-096 专项通过；下一场真实抖音直播仍需复核 Collector 越过历史 5 分钟边界、身份宽限与自然关场封存。回退时恢复 finalfix API 快照，保留全部原始 CSV、已登记媒体和缺口。

### ADR-096～097 后续真实直播复验（2026-12-19 16:03）

- 新场次 `1f22a520-335f-485e-a7b4-0be6d7b6bd77` 于 15:46:01 自动建场并开录。15:49:49 到期的身份复核先出现 `no_response`，Collector 记录“在录授权暂缓 grace_ms=120000”；但旧版录制器仍因监控游标最近成功超过 75 秒，于 15:50:04 以 `STATUS_STALE` 停止 run1 并封存 222201 毫秒。
- 提交 `498fc2a` 增加只属于在录授权的状态刷新缓冲：首次进入 120 秒授权宽限时，允许监控游标在额外最多 45 秒内尚未刷新成功，恢复后重新取得新鲜 LIVE 即清除；仍严格拒绝明确离线、目标变化、凭证失效和到期未知。身份与自动录制定向 91 项通过，Ruff、格式和 mypy 通过。
- 从 `statusgrace-IgITo5/collector-src` 仅重建 Collector，其他六个容器实例未变。新 Collector 于 15:54:21 自动启动 run2，15:54:54 进入 `RECORDING`，持续 378.513 秒至 16:00:59 `STREAM_ENDED`，完整越过历史 5 分钟 B 帧边界，过程中没有再次出现 `STATUS_STALE` 或 `SpoolTimelineError`。
- 场次于 16:03:08 正式 `CLOSED / OFFLINE`。只读观察器退出 0：`ARCHIVE_DECODED`，2 次封存、11 片、真实媒体 600714 毫秒、场次跨度 857511 毫秒、断流恢复区间 222201～478998 毫秒、覆盖率 70.0532%。两段摘要、登记、时间轴和双轨完整解码均通过。
- 新 WebUI 顶部实际显示“已结束”、发现 15:46:01、结束 16:03:08、已录时长 00:14:17，与场次跨度一致；回放轴标出 00:03:42.201～00:07:58.998 的缺口，点击播放后媒体时间从 2.275 增至 4.755 秒，`paused=false`、`readyState=4`、无错误。
- ADR-096 的 B 帧边界和实际时长显示已在真实新场次复验通过。ADR-097 的独立授权宽限基础逻辑已在旧版触发，修复后的状态刷新放宽路径因 run2 未再次出现 `no_response` 尚无正向真实样本，继续保持 `in_progress`；不得把本次自动重连成功记为宽限分支已正向验收。

### ADR-099 抖音在播状态与取流页短暂不一致（2026-12-19 16:08）

- 李大霄抖音于 16:04:03 被监控确认 LIVE 并自动建场 `6252d207-19c2-4a86-ba0f-3c3340e802ba`，首轮 19 秒后在 `web/enter` 返回房间未开播，以 `ENTER_NOT_LIVE` 预检失败。随后监控持续返回 LIVE 且错误为 0，但原规则不会重试该分类。
- 提交 `f4a2c7b` 新增独立 `ENTER_RECOVERABLE`：原 `ENTER_RETRY` 不扩张；仅已在播、授权目标租约有效、尚未请求媒体的 `ENTER_NOT_LIVE` 失败可在同场下一次新鲜 LIVE 后有界复核，仍受首次加三次和五分钟窗口限制。明确下播无 LIVE 回调，不重试权限、格式、错房、媒体拒绝或已启动运行。
- 自动录制、身份恢复和归档定向 119 项通过，Ruff、mypy 通过。16:07:20 仅重建 Collector，使用 `enterlive-DxFpKh/collector-src`，其他六个容器实例未变，七服务健康。
- 16:07:56 监控恢复新鲜 LIVE 后，系统自动启动同场 run2、`reconnect_attempt=1`，证明 `ENTER_NOT_LIVE` 有限复核真实生效。run2 于 16:08:10 被既有 `REDIRECT_REJECTED` 预检规则拦截，未请求或登记媒体；本项只验收未开播误判的恢复，不替代媒体重定向人工复核。

### ADR-100 抖音受信跳转普通路径点号（2026-12-19 16:12）

- 李大霄 run2 的媒体出口细分日志为 `HTTP 302 reason=PATH_DOT_INSIDE`。官方授权页和候选已取得，拒绝发生在受信 CDN 下一跳的路径语法：旧抖音规则只允许字母、数字、斜杠、下划线和连字符，不接受普通路径段内点号；并非 DNS、TLS、签名查询、权限或媒体损坏。
- 提交 `fb09ef7`。普通抖音首跳仍按原严格规则；常态录制的受信 CDN 路径按非空段允许 ASCII 非保留字符及段内点号，精确小写 `.flv`、查询、HTTPS、公网地址、TLS 和对端不变。路径穿越、编码、连续点、段首尾点、空段、非法字符及错误后缀继续拒绝。
- 媒体路径和录制定向 150 项通过，Ruff、mypy 通过；无数据库迁移。16:11:47 和 16:11:53 仅重建出口与 Collector，使用 `redirectdot-OdjYol` 对应源码，两者健康，其他五个常驻容器实例未变。
- 已有 `REDIRECT_REJECTED` 按 ADR-091 不自动重放，本轮未加载任何一次性人工复核参数；因此修复已部署，但正向真实录制仍待下一场自然直播或用户另行授权后的单次复核。

#### ADR-100 当前场次正向复核（2026-12-19 16:14）

- 用户明确要求继续录制李大霄场次。仅重建 Collector 加载针对最新失败运行 `de54e9cf-42d8-4eba-95e6-f408a2c0d8fb` 的一次性复核参数，仍使用 `redirectdot-OdjYol/collector-src`。
- 16:13:38 取得新鲜 LIVE 后启动 run3，代次 3、attempt 2，运行记录明确绑定 `reviewed_redirect_run=de54e9cf`。16:14:08 进入 `RECORDING`，PID 895、租约有效，首个 MKV 已增长到 3145728 字节，多个 TS 持续生成；出口不再报告 `REDIRECT_REJECTED`。
- 本次是单次授权复核，不放宽 ADR-091 的未来拒绝。当前结果证明新的普通点号路径规则在真实 302 上生效，继续等待自然关场后再做最终封存验收。
