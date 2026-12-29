# M1-02 · 已封存录像回放与断流定位

2026-12-18，UI-006、AT-003、AT-012、CAP-06、ADR-013。仅播放已登记的本地录像。不取流，不触发录制和模型，不更改原片或录制状态。

## 入口与边界

- 工作台逐字稿上方展开「媒体回放」。浏览器原生控件操作当前片，下方会话滑条使用整场偏移。点击逐字稿时间、主题引用或右侧断流区间重新定位。未录制会话保留空状态，文稿接口失败时录像仍可独立读取。
- 会话区间左闭右开。相邻录像在前片结束后自动播放下一片。按 [ADR-089](../../adr/ADR-089.md) 衔接紧邻可播放归档间 1～34 毫秒的 UNKNOWN、PTS 间隔。断流、停录、其他缺口、未登记区间或不可用片段仍停止，用户可选下一段。时间轴文字缺口与录制断流分别展示。不会按录制总时长、固定 60 秒或片序号推算偏移。
- 登录后读取 `GET /api/v1/live-sessions/{session_id}/playback`，一次最多 8192 个区间，冲突则拒绝。仅识别已结束且 PTS、内容归属和媒体状态一致的合成封存片及已写最终清单的 STOPPED 试录片。播放路径追加服务器返回的片段 UUID。打开时复核状态、断流、归属和文件摘要，过期返回 410，缺失返回 404，拒绝符号链接。
- 单进程同时最多两次派生与发送。服务端按需派生 MP4（支持单区间 Range）或 HLS 的 TS 片。客户端只接收派生副本，不在事务中等待 FFmpeg。正常请求结束清理临时文件。进程硬退出后遗留的读取保护需对账。每个请求重新封装，未做缓存或编码转换。仅验证 H.264/AAC。自动换片可能有加载停顿。
- 2026-12-29 开发版与[隔离验收](../M1-05-isolated-20261229.md)将正式 MKV 单片上限从 64 MiB 调到 128 MiB，单次派生输出须小于 192 MiB。上限按片计算。整场可超过 1 GiB。回放索引、MP4、HLS、归档音频与补尾共用录像读取上限。持目录共享锁逐级打开，校验大小、摘要、文件身份和修改时间，FFmpeg 重试只从原描述符回读，不覆盖已有输出。原有 WAV、合成输入等独立限制保留。[当晚发布](../M1-05-release-20261229.md)已核对 API、主 Worker 和 Scheduler 在用版本。超过旧上限的合成片通过派生回放和归档读取，真实高码率场次待验。
- 本机 auth-local 组合使用独立 finintel-playback-api 镜像。先准备同架构同 Ubuntu 版本的 finintel-backend 和 finintel-collector 镜像。使用 deploy/docker/playback.Dockerfile 从本地镜像提取 FFmpeg、FFprobe、动态加载器、依赖与许可文件。仅媒体子进程使用该库路径。标准镜像构建脚本同步生成回放镜像、烟测实际转封装和解码双轨，本地 API 就绪检查验证媒体工具。升级基础镜像需重新构建回放镜像。普通 Compose 的基础 API 镜像没有媒体工具。[ADR-132](../../adr/ADR-132.md)

## 验证

- backend 中 `.venv/bin/pytest -q tests/test_openapi_contract.py tests/test_session_api.py --tb=short` 退出 0，13 项通过，TestClient 有弃用提示。变更 Python 文件 Ruff、格式、mypy 修正导入和行类型后通过。apps/web 中 `pnpm api:check` 退出 0。
- 独立源码快照中 `bash scripts/test_m1_pipeline.sh` 退出 0，临时 PG17 共 61 项通过。test_playback.py 包含真实 FFmpeg 合成录像、跨片、5 秒缺口、鉴权、跨场次拒绝、Range 206/416、模拟 STOPPED 元数据、篡改、符号链接与读取保护释放。
- apps/web 中 `pnpm build --outDir /private/tmp/m102-play-build` 退出 0，主包约 894 kB，有体积提示。变更 TS 文件 ESLint、Prettier 及 `node_modules/.bin/vitest run LivePage LiveWorkbench` 修正空状态和模拟接口后退出 0，19 项通过。
- backend 中 `uv run --offline --frozen --extra browser --isolated python ../apps/web/scripts/test_live_lookup.py`。首次片内定位超时，补齐 Range 模拟响应及监控接口后退出 0。Chrome 沙箱 390、1440 宽实播合成 MP4，覆盖自动续播、断流停止、显式恢复和文字跳至第二片 1 秒，另有六项原有工作台回归。浏览器使用模拟 API，未在用户库写入样本。
- `docker build --network=none --pull=false -t finintel-playback-api:linux-arm64 -f deploy/docker/playback.Dockerfile deploy/docker` 退出 0。断网只读临时容器执行合成 MKV 派生，输出 48925 字节 MP4，退出 0。

无数据库迁移。回退时恢复上版网页入口、撤回本轮 API 路由和本地镜像配置，只重建 API。保留媒体与原有采集进程。真实录像、长播性能、真机及浏览器编码兼容性尚未验收。下一步可离线压测长场次索引和重复 Range 读取。

## 本机部署记录

- 提交 `35db749`。保留运行实例原有 FININTEL_DATA_DIR、FININTEL_SECRET_DIR 目录引用及 compose.yaml、deploy/auth.compose.yaml、deploy/auth-local.compose.yaml、deploy/lan.compose.yaml 组合。首次仅使用示例环境时密钥挂载路径不符，退出 1，原 API 保持健康。核对原挂载后执行 `docker compose … up -d --no-deps --no-build --pull never --wait --wait-timeout 90 api` 和 `docker exec finintel-demo-web-1 nginx -s reload`，均退出 0。未重建采集器、数据库或执行迁移。
- 保留旧静态文件，复制新资源后原子切换入口。旧入口备份在 `/private/tmp/m102-replay.SUDVMT/previous.html`。本机 8080 的入口、index-BStHl1_I.js、index-KxPH7ggx.css 经 curl 与 cmp 比对一致。API 使用 finintel-playback-api:linux-arm64，FFmpeg 6.1.1。健康接口 200，回放索引及分片未登录均 401，不存在的地址 404。最后七个服务健康。API 仍按本机既有配置挂载工作区源码，可能加载并行改动。未用真实登录会话读取用户录像。
- backend 下 `.venv/bin/python ../scripts/validate_openapi_official.py` 退出 0。工作区 `validate_final_design.py` 因已有本地 secrets 目录退出 1，未改动该目录。以 `git archive 35db749` 导出的独立快照执行同一设计检查退出 0。

## 2026-12-18 · 真实直播回放文件验收

M1-02、UI-006、CAP-06、AT-003。使用两份本机已保存、来源标为直播回放的 B 站 H.264/AAC 文件，各取前约 100 秒。原始文件仅作读取，派生片在临时目录生成，不写用户库，不提交录像、标题或账号。FinIntel 本机试录仍受 [CDN 403](bili-trial.md) 阻塞，本轮没有访问平台。样本中没有已确认的自然断流。

### 复现

在仓库根目录执行 `bash scripts/test_m1_pipeline.sh --local-playback "$LOCAL_MP4" "$WEB_DIST"`。显式传入授权 MP4 和构建目录的绝对路径。样本需覆盖约 100 秒，前段跨越一次 60 秒分片，关键帧可供切分，测试 TS 不超过 64 MiB。普通回归不读取本地录像。

- scripts/test_m1_pipeline.sh 创建一次性本机 PG17，apps/web/scripts/check_local_playback.py 不重编码地按关键帧切分，取第一、三段送入 RecorderSupervisor，以舍弃的中段实际时长注入 DISCONNECT。复用测试录制入口，媒体本身来自真实直播回放。浏览器请求通过进程内 HTTP 访问真实会话、回放索引及 MP4 接口。登录、健康、监控及事件等外围依赖用测试环境替代。浏览器仅允许测试来源，不保存画面和声音。
- 两份样本分别在沙箱 Chrome 1440 和 390 像素下验证，均退出 0。检查解码帧数和播放进度，快进到片尾前 0.9 秒观察自动衔接。跨片点 60.136 秒。注入的断流为 [80.136, 90.136) 秒。验证缺口暂停且没有预取后片、手动继续并解码、返回缺口、恢复前 1 毫秒仍无画面、恢复点命中后片及回查第二片 1.25 秒。未做整场连续播放、手机真机或真实断网重连验收。
- backend/src/finintel/recording/playback.py 以片段在本轮运行中的起点平移原始时间戳，避免 FFmpeg 按最早音轨归零。修复前第二片画面起点 128 毫秒，修复后 ffprobe 为 0。第二片登记 20000 毫秒，Chrome 片长由 20127 变为 19999 毫秒。首片登记 60136 毫秒，Chrome 片长仍为 59999 毫秒，不推测末尾缺失的画面。apps/web/src/pages/live 下 playbackTime.ts、Playback.tsx、LiveWorkbench.tsx 和 LiveWorkbench.test.tsx 将断流时间显示到毫秒。无法定位的片尾明确提示，避免回到片头误播。
- 本机部署镜像的断网临时容器复测同一来源前 78 秒。仅探测元数据时管道提前关闭，退出 1。改用 ffprobe -count_frames 全片解码，退出 0，第二片 H.264 399 帧、AAC 776 帧，起点均为 0。
- 独立快照执行 `bash scripts/test_m1_pipeline.sh` 退出 0，62 项通过。apps/web 执行 `pnpm build` 及 `node_modules/.bin/vitest run LiveWorkbench LivePage` 退出 0，20 项通过，主包约 895 kB。变更文件 Ruff、mypy、ESLint 及格式检查通过。无数据库迁移，回滚前后端回放文件并恢复旧网页入口，保留原媒体。下一步用确有自然断流记录的本地场次复核，不自动重试 CDN。

### 真实回放验证后的本机部署

`20e017f` 独立提交快照包含总览更新 9e850df。静态设计检查、`pnpm build`、`node_modules/.bin/vitest run LiveWorkbench LivePage App.test.tsx`（41 项）通过。使用首份真实文件对最终网页构建重跑上述命令，桌面和模拟触摸均退出 0。API 沿用现有源码挂载，确认 playback.py 与提交一致后执行 `docker restart --timeout 12 finintel-demo-api-1`，退出 0。未重启采集器。原子切换网页后，8080 的 HTML、index-Cm8fCJir.js、index-KxPH7ggx.css 与提交构建逐字节一致。健康检查 200，匿名索引与分片请求均 401，七个服务健康。旧入口临时备份 /private/tmp/m102-real.YCSU69/previous.html。未将外部录像写入演示库，未对用户登录会话执行回放。

### 2026-12-18 自采录像与断流复核

沿用 [单场录制证据](bili-trial.md) 的已封存 MKV，未发起新取流或重连。只读查询发现真实运行 2 次 FAILED、1 次 STOPPED，1 场 1 个视频片段，recording_gaps 共 0 条。失败启动不计为断流。通过本机 8080 的独立登录会话核对 manifest 首片大小、SHA-256、索引归属、MP4 Range 206、解码和片内定位。部署前 1440 像素桌面和 390 像素模拟触摸均通过，浏览器时长 20058 毫秒，登记 20066 毫秒，定位 10033 毫秒。

回放 API 增加可空的 gap_cause、gap_precision。界面区分断流、手动停止、采集暂停和未知空档，标记估算时间。仅对紧邻的可用片段提供回看或恢复。副本执行 `bash scripts/test_m1_pipeline.sh --local-playback "$MKV" "$PWD/apps/web/dist"` 退出 0。临时 PG17 和本地回放 API 中注入 [8067,12067) 毫秒缺口，两种视口均验证停播、无后片预读、回看前 3 秒、再次停播、手动恢复和片内定位。未修改原录像或演示库片段。自然断流后自动续录及真实跨断点回放仍待有相应记录的授权场次验证。

独立快照执行 `bash scripts/test_m1_pipeline.sh` 64 项通过，网页目录 `node_modules/.bin/vitest run LiveWorkbench LivePage App.test.tsx` 44 项通过，`pnpm build`、`pnpm api:check`、`backend/.venv/bin/python scripts/validate_openapi_official.py`、变更文件 Ruff、mypy、ESLint 和 Prettier 均退出 0。主包约 896 kB，仍有体积警告。无数据库迁移。回滚时恢复旧网页入口及旧版回放模块后重启 API，保留媒体和历史数据。

#### 72e6082 部署复验

独立提交快照运行 `scripts/validate_final_design.py` 退出 0，回放相关源码与测试构建一致。`test_live_lookup.py` 离线 8 个场景退出 0。沿用工作区源码挂载（含并行采集开发改动），只执行 `docker restart --timeout 12 finintel-demo-api-1` 和网页入口原子切换。8080 返回的 HTML、index-DF81qsFJ.js、index-KxPH7ggx.css 与构建逐字节一致，健康检查 200，7 个服务健康。只读复查另有 1 次 RECORDING，未干预，仍只有原有 1 片，缺口 0 条。

在 backend 执行 `uv run --offline --frozen --isolated --extra browser python ../apps/web/scripts/check_deployed_playback.py "$MANIFEST" --password-file "$PASSWORD_FILE"`。首次桌面播放完成后因退出缺少幂等键而退出 1，旧测试上下文已关闭，服务端会话未确认注销。补齐请求头后重跑退出 0，两个视口均自然播完 600 帧，时长 20058 毫秒，回定位到 10033 毫秒，各 3 次媒体响应均为 206，两次退出成功。静音播放未评估听感。修正限于本地脚本，不改变已部署产物。

### 2026-12-18 同场封存后的断点复验（AT-003）

- 只读复查同场两次 STOPPED，共 11 片。唯一登记空档为 [20066, 523030) 毫秒，原因 CAPTURE_PAUSE，按时钟估算 502.964 秒。第 4 次运行终点 1087096 毫秒。无自然 DISCONNECT，不把下播或试录后的人工续录算作自动恢复。未触发新的平台取流。
- 沿用上节部署验收命令。扩展 check_deployed_playback.py 检查所有相邻区间首尾相接，实际播放至空档、停止、末端前 1 毫秒仍无播放器、点击继续后解码并核验恢复点片内偏移小于 25 毫秒。触摸端首轮等待超时，重跑一次 Range 校验失败，未确定根因。将浏览器等待调至 45 秒、两次独立会话间隔 5 秒后，1440 和 390 均退出 0，首片时长 20058 毫秒。未验证并发回放稳定性。
- 真实长录前两片 ffprobe 视频起点 0.066、60.066 秒。默认拼接副本分片数不符，直接拼 TS 有坏包，均未计通过。按首个音轨起点差 59.990 秒设置 concat 第一片时长，流复制前 100 秒至临时 MP4。沿用临时库 --local-playback 命令，双端退出 0，60067 毫秒自动跨片，注入 [76067,86067) 毫秒缺口后停播、回看及恢复通过，首片浏览器比登记短 14 毫秒。原件未修改。
- 依据 ADR-065，bili_trial.py 用已成功封存后的重连次数区分自动恢复和首次续录。session.py、supervisor.py、tail.py 在正常封存与尾片恢复时保留跨运行估算精度，运行内仍按 PTS。未更改重连资格、次数和授权。test_bili_start.py 使用合成 FLV、临时 PG17 和本地媒体出口，在 EOF 后模拟下一次同场 LIVE 回调，验证续录链、两种空档与回放索引。首次测试将最终音频批数误用作滚动批数，修正模拟提交状态后 bash scripts/test_m1_pipeline.sh 退出 0，64 项通过。后端 python -m pytest -q tests/test_recording*.py 退出 0，88 项通过。变更文件 Ruff、mypy 通过。
- 无迁移。回滚恢复采集器原版本再重启，保留媒体、空档和审计记录。下一步仅在获授权场次出现自然断流后核对真实重连和时间线，不跨场续录。

### 2026-12-18 实际封存与断流样本分开验收

本轮只读既有授权场次，未启用采集。两项检查新增 `--require-disconnect`。封存通过但无对应断流、或浏览器双端未同时覆盖断流时退出 3，不能登记 AT-003 通过。普通回放验收可省略开关。封存工具退出 2 表示等待关场，校验异常退出 1。

- 在仓库根目录运行 `docker exec -i finintel-demo-api-1 python - "$SID" --require-disconnect < backend/src/finintel/recording/archive_check.py`。对照会话、连续运行序号、递增租约代次、前次运行标识、时间范围、取流和封存信息。时钟估算缺口不得超过上次结束到本次取得租约的间隔。回放索引逐片对照登记，核对事件、摘要和逐片解码。实测 2 次封存、11 片、实录 584132 毫秒，仅有 502964 毫秒暂停，严格模式退出 3。
- 在 backend 目录运行 `uv run --offline --isolated --frozen --extra browser python ../apps/web/scripts/check_deployed_playback.py "$MANIFEST" --password-file "$PASSWORD_FILE" --require-disconnect`。使用同场首片清单。桌面与模拟触摸均在 20066 毫秒停止、523030 毫秒恢复，并自动跨越 583096 毫秒片界。后片解码后采样检查进度条与片内时间换算偏差小于 300 毫秒，严格模式退出 3。只抽查首个满足长度条件的连续片界，未测全场每一帧。
- 在 backend 运行 `.venv/bin/python -m pytest -q tests/test_archive_check.py` 退出 0，17 项通过，覆盖断流证据、错误归属、代次、时钟上限、伪造精度和缺失记录。变更脚本 Ruff、mypy 通过。
- 两个工具即使都返回 0，也只能证明已登记的断流与回放相符。自然断流来源还需同场观测及无人工干预记录。当前无自然断流样本。下一步在有授权样本时复核这一项。仅发布只读验收脚本，无数据库迁移，回退使用上一版脚本。

#### 发布复验

本机发布目录为 `data/releases/<提交短哈希>/`，保留上述两个工具的仓库相对路径。API 通过标准输入运行封存检查，浏览器脚本由本机 Python 运行，无需重启常驻进程。b08ce75 发布副本两项均复现退出 3，结果与上文一致。独立快照运行 `PYTHONPATH=src .venv/bin/python -m pytest -q tests/test_archive_check.py tests/test_recording*.py` 105 项通过，1 条 Starlette 弃用警告。静态设计检查首次发现 ADR-066 状态和表格索引缺失，补齐已批准决策的元数据后通过。按 backend 的 Ruff 配置调整浏览器脚本换行后 lint 与格式检查通过。

### 2026-12-19 连续归档与小窗（ADR-105）

归档回放新增只读连续清单 `GET /live-sessions/{session_id}/archive-hls/{program_id}/index.m3u8` 与临时分片 `{sequence}.ts`。连续段由正式已登记且可播放的相邻 MKV 组成，真实缺口不跨越；每片仍在事务外由 FFmpeg 从已核验源片流复制为 MPEG-TS，原片不变，不读取录制暂存目录作为正式来源。详情页和原生画中画继续共用 `Playback` 与同一个 `<video>`。

- 后端应用 `test_archive_hls.py`、回放前缀及 OpenAPI/录像读取定向测试 89 项通过。`bash scripts/test_m1_pipeline.sh` 使用临时 PG17 的正式回放集成通过，覆盖清单鉴权、两段正式 MKV 临时转封装、ffprobe 双轨识别、稳定性与读取保护释放。
- Web 全量 Vitest 20 文件 275 项通过；新增连续归档测试验证跨片只建一个 HLS 引擎、仍为一个 `<video>`，真实断流不并入清单。
- `bash scripts/test_m1_pipeline.sh --local-playback /private/tmp/finintel-pip-source.mp4 /private/tmp/finintel-pip-build` 在独立临时 PG17 与沙箱 Chrome 中，以合成本地 100 秒 H.264/AAC 录像验证 1440、390 两种视口。两视口均跨过 60064 毫秒片界，前后为同一 video 对象和同一 MSE `src`，实际请求 `0.ts`、`1.ts`；真实断流 [76064,86064) 毫秒停播，回看、跳过恢复、前 1 毫秒无画面和再次定位通过。
- 验证范围是合成媒体与浏览器媒体元素，不包含真实系统浮窗人工长时间观看、真实平台直播编码差异或部署后验收。单段和不支持 HLS 的浏览器沿用原分段路径。

#### ed67caf 重新部署

首次门禁发现李大霄抖音在途直播和两路 B 站直播/未知监控，未更新服务。用户随后明确要求重新部署，授权本次 API 与静态 Web 更新。发布目录 `data/releases/pip-continuous-ed67caf` 从运行中 API 快照复制源码，只覆盖本提交的 `playback.py`、`live_hls.py`，容器内 SHA-256 与提交一致。Compose 以 `--no-deps --no-build --pull never` 只重建 `finintel-demo-api-1`；其余六个常驻容器的 ID、启动时间、重启次数和健康状态保持不变，未停录或豁免任何直播。新 API 健康，本机和局域网 `/api/v1/health` 均为 200，匿名归档清单为 401。

Web 从同一提交构建到发布目录，先复制全部带哈希资源再原子替换 `apps/web/dist/index.html`，旧资源和 `previous-index.html` 保留。两个入口返回的新入口 SHA-256 为 `f2bc0b304d4da0fa92af3213e9f74a1aa919687d60f353ae6d2d25ecf3233538`，新入口、LivePage、HLS、CSS 资源均 200。最终发布构建通过 `--local-playback` 在临时 PG17 与 Chrome 1440、390 像素再次验证连续跨片、断流停播、回看、跳过和恢复。未访问真实平台或读取用户登录录像；系统原生浮窗人工观察与真实长场次仍待验证。

## 2026-12-18 录制详情与本地直播复测

M1-02、UI-006、ADR-081。本轮仅核对本机场次的详情和本地播放。既有录制继续运行，浏览器没有另行向平台取流。

- 后端在 backend 运行 `.venv/bin/pytest -q tests/test_bili*.py tests/test_config.py tests/test_auto_capture.py tests/test_recording*.py tests/test_tail*.py tests/test_archive_check.py --tb=short`，282 项通过，有 Starlette 弃用警告。仓库根目录 `bash scripts/test_m1_pipeline.sh` 临时 PG17 共 96 项通过。覆盖首片、完整批次、间隔前的历史回看、摘要变化、无效租约和错误会话。三份后端源文件和两份测试的 Ruff 检查、格式检查及 mypy 通过。
- 在 apps/web 运行 `pnpm exec vitest run src/pages/live/RecordingNotice.test.tsx src/pages/LivePage.test.tsx src/pages/live/LiveWorkbench.test.tsx`，84 项通过。DOM 模拟器缺少媒体 load，真实解码另测。修改文件 ESLint、`pnpm exec tsc --noEmit` 和 `pnpm exec vite build --outDir <隔离发布目录>` 均通过。以上命令退出 0。
- 保留原 Web 入口与 API 快照，独立更新 API。首次 Web 发布检查发现同名 HLS 调试映射文件因输出目录不同而不一致，切换前停止。保留原有映射并比对已有运行资源后原子切换入口。两份采集相关快照的 Compose 校验和断网容器导入通过，未热替换录制进程。
- 使用 `uv run --offline --isolated --frozen --extra browser python -` 运行仅访问本机的 Playwright 检查，独立登录后退出。首次强制点击已自动隐藏的控件未返回直播，直接点击超时。改为移入视频唤醒控件再正常点击，两次成功。第二次连续观察 90 秒，每 2 秒采样共 45 次，顶部从约 00:35:11 到约 00:36:41，达到估算上限时短暂停住，无倒退。已确认窗口从 0–2100446 ms 变为 0–2191070 ms。视频累计帧数由 144 增至 2310，采样时无缓冲提示和媒体错误。拖到第 30 秒后读到 33.64 秒，点击返回直播后再次出画。索引、清单与 TS 请求均为 HTTP 200，重连 0。该样本有本地播放延迟，非低延迟或长稳验收。
- 本场使用旧采集进程，仍按五片一批发布。21:20 旧进程仅记录四个已校验 MKV，后续分片因毫秒偏差有封存风险。独立副本逐片转封装、音视频解码和摘要校验，原片不改写。21:21 已存 36 段。副本不作为正式登记，未认定 AT-003 或关场回放通过。采集与出口只允许在自然关场、无活动场次、无运行及有效租约后切换。下一场确认逐片发布与最终封存。

### 本场自动续录后的补充证据

- 21:24:50 第一次运行因 SpoolTimelineError 中断。TS 394 终点 2372.321 秒，395 起点 2372.318 秒，倒叠 3 毫秒。21:25:00 第二次运行开始。21:29:59 再次发生同类中断，TS 46 终点 284.371 秒，47 起点 284.369 秒。21:30:10 第三次运行开始。三次运行的租约代次依次为 10、11、12，同场自动重连两次。未人为断流。此现象发生在旧采集进程，ADR-080 的 1 毫秒规则也会拒绝这两处。
- 第二次运行期间用本地 Chrome 复测，直播正常出画，页头显示自动重连 1/3。重新打开后已确认时长只有 455494 毫秒，原因是前一次运行只正式登记至 243000 毫秒。时长冻结解决同一录制期间的短时抖动，不能恢复跨运行遗漏的媒体登记。UI-006 跨中断的完整回放仍有缺口。
- 前两次运行通过原始 CSV、非空文件和摘要核对后，用 FFmpeg `-c copy` 单独转封装，`-xerror -map 0:v:0 -map 0:a:0 -f null -` 逐个解码。首轮检查发现末尾还有一个零字节文件，按完整行与非空文件重新核对后分别通过 40 段和 5 段。零字节文件及缺少 CSV 行的 TS 均保留，不作可播放录像登记。系统分别登记 4 段和 4 段。不能把系统登记缺口的长度当作真实断流时长。更改 TS 反向间隔限制或补登记需要单独确认。
- 首次合并独立 MP4 时遇到 DTS 回退，退出 1，失败文件隔离。使用 FFprobe 验证 40 个原始 MKV 在同一时间轴上音视频各自的 PTS 严格递增后，按原始起点间距用 FFmpeg concat 和 `-c copy -bsf:v setts=dts=PTS` 输出独立 MP4。时长 2400.450667 秒，全片音视频解码退出 0。默认 null 输出曾报告同一输出时间戳，另用 FFprobe 检查成品 52698 个视频包和 112521 个音频包，各轨 PTS、DTS 均严格递增，末 30 秒按原始时基解码退出 0。该文件仅用于独立播放。

### 2026-12-18 归档分片毫秒间隔复验（ADR-084）

- UI-006、AT-003、AT-012 的归档回放部分。后台原始索引有 72 个视频和 38 处间隔。实测旧版在 62999 毫秒停播，63000 毫秒已有下一片。修改前对新增的边界场景运行 `pnpm exec vitest run src/pages/live/LiveWorkbench.test.tsx -t '相邻归档间|保留 .* 毫秒'`，退出 1，1～5 毫秒的 5 项失败，7 项保护用例通过。
- `playbackTime.ts` 建立回放视图，`LiveWorkbench.tsx` 和 `Playback.tsx` 共用视图定位、预载、续播和显示缺口。原索引、真实起止点、文字时间及已录时长不变。`LiveWorkbench.test.tsx` 覆盖 1～5 毫秒、6 毫秒、原因与精度、不可用片、非紧邻及无显式缺口。
- 在 apps/web 运行 `pnpm test` 退出 0，18 个文件、215 项全部通过。jsdom 不实现媒体加载，另做 Chrome 实播。`pnpm lint`、`pnpm format:check`、`pnpm build --outDir "$STAGE/dist"`（含 TypeScript 检查）均退出 0。构建有大包提示。验收脚本 `apps/web/scripts/check_deployed_playback.py` 改用有名称的会话滑条，逐处核验跨片后的视频帧、播放时钟或缺口提示与显式恢复。在 backend 按项目配置修正一处长行后运行 `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`uv run --offline --frozen --isolated --extra browser mypy` 检查该文件均退出 0。
- 保留旧入口与哈希资源，复制新版静态资源后原子切换 index.html。8080 实际返回的 HTML、index-DyciJ1Jb.js、index-BUDVhX3G.css 和 HLS 包与构建逐字节一致。7 个服务均健康。没有重启服务、迁移或重新取流。回退时原子恢复已保存的旧入口（index-C0CXSknx.js）。部署后逐个读取原始 CSV 和独立副本清单，复算 72 个 MKV 与 72 个 MP4 的 SHA-256，均与原清单一致，播放列表逐项匹配。
- 在 backend 以 `PYTHONPATH=../apps/web/scripts uv run --offline --isolated --frozen --extra browser python -B -` 打开隔离 Chrome，仅允许本机 8080，读取本场正式索引后调用 `check_deployed_playback.verify_gaps(page, spans, index_url)`。1440 宽度退出 0，逐处从间隔前开始播放。28 处自动衔接并验证后片帧数、会话时钟。2 处断流、1 处录制暂停及 7 处较长 PTS 缺口到点停止，提示和手动恢复通过。索引 200、143 次媒体响应均为 206。已结束，实录 4238389 毫秒，时间轴 4931850 毫秒，顶部已录 01:10:38。
- 同一隔离方式模拟 390 像素触摸视口退出 0。拖到 62999、4464154 毫秒分别定位后片 63000、4464156 毫秒，片内偏移小于 25 毫秒。正常片界 122999 毫秒自动续播。末片自然播放到 4931850 毫秒。两次均正常退出登录。此为逐个片界定位检查，未从头到尾连续播放，未验收移动真机。下一场复核自然录制新生成的片界。
- 本地运行目录触发设计检查脚本的配置文件存在性断言，未读取或移走本机配置。设计检查在独立 Git 源码快照运行。
