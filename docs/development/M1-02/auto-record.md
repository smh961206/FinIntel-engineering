# M1-02 P0 双平台常态自动录制

[ADR-074](../../adr/ADR-074.md) 已获用户批准。2026-12-18 在本机 finintel-demo 部署，Web 端口 8080。沿用账号的直播监控，不修改作品开关、监控对象或唯一直播平台。

## 配置与运行

基础 Compose 仍默认 Fake。已授权实例在 auth.compose.yaml 及本机覆盖文件之后追加 deploy/auto-record.compose.yaml，Collector 与 auth-egress 必须同时启用。不得同时加载旧单场录制配置。当前本地只读源码快照在 data/releases/auto074-RNqFN7，按 c2a7cbf 加本次 13 个采集模块生成。其 collector.yaml 挂载两端代码并保留部署前的 B 站验收预留编号。AUTO_RECORD_AFTER、AUTO_RECORD_RESERVED_ID、AUTO_RECORD_REVISION 仅用于接续该次验收，新部署无需设置。

再次更新这两个服务时须保留常态覆盖配置和兼容版本。重建前检查无在录、无未封存运行、无有效录制租约。回退时移除常态及本次快照覆盖，恢复之前的兼容普通监听版本，保留媒体和数据库。无需数据库迁移。不要在验收结束后自动回切单场试录或仅监听模式。

## 验证

- backend 下 uv run --offline --isolated --frozen --extra browser 运行 mypy，13 个采集模块及两份测试共 15 文件通过。Ruff check 通过。
- 同环境 python -m pytest -q tests/test_auto_capture.py tests/test_config.py tests/test_bili_trial.py tests/test_recording*.py 退出 0，165 通过。含同平台并发、拒绝错误主播、场次错配、受限媒体和配置互斥。
- `PYTEST_ADDOPTS="-k 'auto_record or bili or manual_stop or live_progress'" bash scripts/test_m1_pipeline.sh` 退出 0，25 通过，57 未选。一次性 PG17、假平台、私有套接字和真实 FFmpeg，双平台各两场，验证每场封存、重复回调及新调度器不重复拉流。测试人工设置两场间的关场状态，不等价于真实自然下播。
- backend 下 `PYTHONPATH=src uv run --offline --isolated --frozen --extra browser python ../scripts/check_auto_record_browser.py` 退出 0。离线沙箱 Chrome 截获合成 web/enter，忽略错误房间，阻止播放器请求 FLV。
- Compose config --quiet、up -d --no-deps --no-build --pull never --wait --wait-timeout 100 auth-egress collector 退出 0。7 服务健康，8080 返回 200。容器内核对 auto_record、capture 开启、付费关闭、无单场限制、两个私有套接字可见。两平台凭证 VALID，B 站一账号 16:01:21 成功轮询 OFFLINE，抖音无已开启监控账号。无在录场次。

## 尚待验收

AT-001、053、054 的真实双平台跨场自动触发、自然下播封存、断流重连及回放仍需真实样本。未人为开播或制造断流。若官网未提供符合要求的 HTTPS FLV、出现交互验证或平台拒绝访问，守卫会停止取流。通过直播详情查看录制状态、失败分类和重连次数。超长直播仍受存储保护限制，未启用转写或付费处理。

## 2026-12-18 19:18 B 站真实首录失败

- 本地只读数据库查询退出 0。19:18:26 自动创建 ACTIVE 会话并触发首录，19:18:57 运行 FAILED，已进入媒体管道但无已登记录像、无有效租约。Collector 日志为 `录制停止 ValueError`，出口同期出现 ConnectionResetError，无法由日志确定断开方向。
- 磁盘保留一个未封存 MKV 和六个 TS。只读检查 `spool.csv` 的五个已关闭分片，毫秒起止为 0～6000、6001～12001、12000～18001、18000～24000、24000～30000。该序列会确定触发现有滚动连续性检查，且失败时间及无滚动清单与此一致。没有可信摘要，不能把这些材料登记为已封存录像。
- 离线修正滚动和最终 TS 清单的相邻边界统一逻辑，在同一次 FFmpeg 运行内部容纳最多 1 毫秒的边界偏差，沿用前片终点和原始结束 PTS。首片与运行起点仍须精确匹配，较大缺口或重叠仍拒绝封存。保留原始 CSV，不调整跨运行缺口，也不修改录像的 PTS 映射。
- 后端 `.venv/bin/pytest -q tests/test_recording*.py tests/test_tail*.py tests/test_bili_trial.py tests/test_auto_capture.py` 退出 0，172 项通过。新增回归按本次观测的毫秒序列测试滚动和最终读取一致、原清单不变、正负 2 毫秒偏差拒绝。Ruff check、format --check、mypy 退出 0。
- `PYTEST_ADDOPTS="-k 'auto_record or recording_reconcile or recording_tail or live_pipeline'" bash scripts/test_m1_pipeline.sh` 退出 0，临时 PG17 集成测试 13 项通过、70 项未选。
- 首次真实首录及自然下播封存未通过；本次没有成功封存前缀，按 ADR-072、074 不触发同场自动续录。无数据库迁移，原运行及文件留存。

## 2026-12-18 本场人工复核重录

- 用户明确同意本场重新开录一次。按 [ADR-075](../../adr/ADR-075.md) 增加指定首次失败运行的一次性授权。已经失败的运行及未登记尾片保留，重录使用新的录制代次、会话起点至重录起点按墙钟估算缺口。
- 临时 PG17 双平台常态录制和一次性重录回归合计 14 项通过，70 项未选，退出 0。验证旧失败文件仍存在，第二代租约递增、最终缺口登记，重复回调及重启后调用不会再次开录。录制相关非集成 172 项通过，Ruff 和格式检查退出 0，七个非浏览器依赖文件 mypy 通过。
- 本地发布快照 `data/releases/restart074-mtd6x3mj` 基于原常态部署快照，仅覆盖六个改动的采集模块。保留现有 Compose 配置并追加 `restart.yaml`，绑定已失败运行。首次缺少镜像变量的 config 校验退出 1，未触及运行实例。随后沿用原数据和密钥目录引用与示例中的固定镜像，config --quiet 和单独更新 Collector 的 up --wait 退出 0。更新前核实仍 LIVE、只有一条失败运行、全局无有效录制租约和在途运行。未重建授权出口或数据库，付费关闭。
- 19:28:15 本场第二代运行开始，19:28:29 已确认 RECORDING，有效租约 fence=2。19:29:06 复核 5 个已封存 TS、清单和逐片摘要匹配，实际录制进度 30001 毫秒，距会话起点的重录偏移 588799 毫秒；旧未封存 MKV 仍为 15990784 字节。仍待最终下播、整场封存和回放核验。
- 19:31:27 运行仍 RECORDING，6 个已登记滚动批次共 30 个 TS 与 3 个已关闭 MKV 摘要全部匹配，实际录制进度 180001 毫秒，旧文件大小保持不变。独立 API 容器 `finintel-bili-restart-watch-b42ff631` 和 `finintel-bili-restart-timing-b42ff631` 已进入 ACTIVE/RECORDING，媒体挂载只读。自然下播后分别执行封存解码和连续下播计时核验，保留容器退出码与日志。尚未发生自然下播。
- 19:34:24 只读复查发现第二代运行已于 19:32:14 进入 INTERRUPTED，平台仍为 LIVE，无有效录制租约。两只读验收任务仍运行，均观察到 ACTIVE/INTERRUPTED。七个滚动批次共 35 个 TS、三个已关闭 MKV 摘要复核通过，滚动进度 210001 毫秒，三片录像实录合计 180001 毫秒。数据库 MediaSegment 尚无该运行已登记录像。
- Collector 只记录 ValueError，出口同期存在 ConnectionResetError。实际 `spool.csv` 中第 36 片（从零编号 35）结束于 213041 ms，下一片开始于 216002 ms，相差 2961 ms，远大于此前修复的 1 ms 容差。该输入确定会被当前连续性检查拒绝；不能从 CSV 单独判定间隔是源媒体丢失还是分段器时间边界异常。未改写清单或推断缺失画面。保留两次运行的所有原文件，用户批准的一次性重录机会已消费。

## 2026-12-18 用户批准间隔修复与本场异常恢复

- 按 [ADR-076](../../adr/ADR-076.md)，真实 TS 正向间隔保留原始起止并登记 `spool_gaps`，直播 HLS 暴露最新连续窗口；MKV 仍按独立 PTS 封存。异常录制在原文件锁、租约代次及摘要均匹配后登记可信录像，可信录像终点与更长的 TS 前缀分别记录。已登记前缀允许回放，异常尾片不登记。
- 用户批准的第二代运行恢复时，35 个 TS 及 3 个 MKV 的已提交摘要通过校验。恢复事务已经成功登记三片，共 180001 ms；回放索引为 0～588799 ms CAPTURE_PAUSE、588799～768800 ms 三片连续视频。部署新 API 后三片逐一派生 MP4 并完整解码音视频双轨，实际退出 0。原首录 MKV 仍为 15990784 字节；第二代未提交尾片及原 CSV 留存。
- 19:43 在全局无在途录制的前提下发布 `data/releases/recover076-pa2fgc6m/collector.yaml`，当前指定异常运行登记后于 19:43:51 创建第三代运行。B 站媒体出口拒绝 HTTP 302 非法目标，Collector 收到 IncompleteReadError，未启动 FFmpeg。19:47 发布 `data/releases/retry076-88wul6nl/collector.yaml`，仅针对这次启动失败复核原官方媒体描述；19:47:59 第四代运行仍收到非法 302，未启动 FFmpeg。保留原授权出口与其四次顺序连接上限，禁止重启出口重置计数。
- API 单独发布 `data/releases/recover076-pa2fgc6m/api.yaml`，保留原媒体只读挂载。前端使用临时目录构建，原子更新入口 index-CKlbnMJc.js，保留旧入口 /private/tmp/finintel-gap-index-w5ry849c/previous.html 和原有资产；已有同名 sourcemap 保留。19:51 七项常驻服务健康，网页返回已发布资源。两原有观察器仍运行，显示 ACTIVE/FAILED。
- 后端 `.venv/bin/pytest -q tests/test_recording*.py tests/test_tail*.py tests/test_bili_trial.py tests/test_auto_capture.py tests/test_archive_check.py` 198 项通过，Ruff、格式检查和 mypy 通过。临时 PG17 命令 `PYTEST_ADDOPTS="-k 'auto_record or recording_reconcile or recording_tail or live_pipeline or live_playback or live_window'" bash scripts/test_m1_pipeline.sh` 18 项通过、68 未选，含异常 FFmpeg 子进程回收前缀后同场新观测触发自动续录。前端 TypeScript、ESLint、构建、43 项直播工作台组件测试通过。新增真实 2961 ms 间隔 fixture，验证清单保留真实范围、最新 HLS 连续窗口和恢复幂等；实际新取流未通过，未把离线结果计为真实间隔验收。
- 最终 HLS 窗口修正和恢复事件的 31 项定向单测、临时库 7 项集成测试（79 未选）及独立文档快照设计校验均退出 0。19:53 在无在途录制时发布 `data/releases/final076-ualynujw` 的 Collector 和 API 两个只读源码叠加文件，清除三个已消费的一次性编号，常态录制仍启用。重建和 nginx reload 均退出 0，七项服务健康、授权出口未重启。19:53:54 本场仍 LIVE、只有四个既有运行、无有效租约，复查网页入口及 API 180001 ms 的已恢复可播放录像通过。
- 当前本场取流受出口守卫与连接上限阻塞。未改变白名单，未绕过跳转拒绝，未执行付费或平台额外请求。无迁移；回退只能在无在途录制时恢复旧采集/API 快照，保留已经登记及原始媒体。新 API 的 recovered 状态支持是已登记异常录像回放的依赖。
- 工作区设计检查中，已有本机 secrets 目录触发静态检查断言，退出 1。将 Git 基线和本轮文档变更拷入独立快照重跑 `python scripts/validate_final_design.py`，退出 0。
- 回退无数据库迁移。保留失败文件、重录文件和数据库登记；仅待本场结束且无在途录制后移除一次性配置。首次失败不作为自动断流重连验收样本。

## 2026-12-18 本场关场、媒体跳转与异常接管

按 [ADR-077](../../adr/ADR-077.md) 执行 M1-02。申明辉 B 站本场于 19:59:52 确认下播，计时观察器记录连续离线 123.939149 秒、关场前 4 次采样，退出 0。整场观察器报告 CLOSED 后核验退出 1，最后两轮启动失败，录像链不完整。没有发起第五次取流，无法从已结束的直播补录。旧出口的两次拒绝没有具体分类，不能认定是平台拒绝访问，也无法证明本次兼容的格式就是当时的目标。

### 录像保全

- 既有三段共 180001 毫秒。原首录 MKV 没有关闭记录，FFmpeg 提示文件提前结束。第二轮第四片有 CSV 关闭记录但没有已提交的滚动摘要，第五片为 0 字节。保留两次运行的全部文件，未追加任何推断登记。
- 在本机 Git 忽略、权限 0700 的独立目录 `data/recovery/b42ff631-PP1N8l` 保存播放副本、索引及两份 SHA-256 清单。对五个非空 MKV 分别执行 `ffmpeg -nostdin -n -i 输入 -map 0:v:0 -map 0:a:0 -c copy -movflags +faststart 输出.mp4`，使用 `ffprobe` 逐轨测时、`ffmpeg -nostdin -v error -xerror -i 输出.mp4 -map 0:v:0 -map 0:a:0 -f null -` 全量解码、`shasum -a 256 -c` 复核，均退出 0。首录可读视频 29.920 秒，第二轮四段视频 240.001 秒，合计 269.921 秒，存在录制空档。独立导出不计入工作台已封存时长，也不由工作台自动清理。

### 变更及离线验证

- auth/bili_media 处理单一 Location 的等价 HTTPS 表示与安全相对地址。每跳仍核验官方域、查询、路径、公网地址、TLS 和对端。重定向拒绝与握手前网络失败通过不同的私有状态码报告。日志不保存目标，401 和 403 停止。超限、越界和访问拒绝不重试。
- automatic、bili_trial、retry、lease、supervisor 复用新 LIVE 和新取流授权。按数据库最后一次运行、同场身份指纹和原五分钟窗口恢复。网络故障不重置序号，首次仍无媒体时明确记录等待缺口。live_control 保留等待期间的手停。auth_collector 每 15 秒调用 reconcile，对过期常态录制持原文件锁核验后登记，保留未确认尾片。archive_check 校验中间网络失败、授权与续录链。
- `cd backend && .venv/bin/pytest -q tests/test_recording*.py tests/test_tail*.py tests/test_bili_trial.py tests/test_auto_capture.py tests/test_archive_check.py --tb=short` 退出 0，最终 214 项通过。临时 PG17 定向选择录制、手停和直播等 47 项通过，45 未选。最终 `bash scripts/test_m1_pipeline.sh` 退出 0，完整 92 项通过。涵盖断流、网络重试、权限拒绝、不合法跳转、原进程持锁、续录与重试上限。
- `bash scripts/test_m1_pipeline.sh --auto-restart` 两次均退出 0。独立临时容器使用合成 FLV 与真实 FFmpeg，在出现已关闭片后强制停止并重新启动测试容器，等待真实租约到期。旧代有效期内禁止接管，过期后复核摘要、递增租约代次并续录。最终一次回放缺口 60064～113345 毫秒，前后片双轨解码通过。合成输入加速，测试场次原点预调 80 秒，未篡改租约时钟。此测试未访问真实平台。
- Ruff 格式、检查和 `MYPYPATH=tests:tests/integration uv run --offline --isolated --frozen --extra browser mypy` 对变更的 14 个 Python 文件通过。首次本机默认环境缺 Playwright，直接加入源码路径使第三方代码被严格检查，改为锁定的独立环境后退出 0。独立 Git 快照运行 `python scripts/validate_final_design.py` 校验文档和任务图。首次因新增 ADR 索引状态格式退出 1，按既有格式修正后复验退出 0。

### 部署与回退

- 20:07:39 复查无开放场次、在录或有效租约。沿用本地 Compose 参数与挂载，叠加 `data/releases/auto077-eo9asm2j` 的 auth-egress.yaml、collector.yaml 和独立 API 配置。两组 `config --quiet`、`up -d --no-deps --no-build --pull never --wait` 及 nginx reload 退出 0。未重启数据库，未删除观察器。
- 首次 API 快照中的旧离线核验器限制运行必须仍为 RECORDING，已中断运行触发 ValueError。20:08:56 以 api-verified.yaml 单独更新 API 核验模块。20:09:05 只读复查原场 CLOSED、无租约、三段回放 180001 毫秒、滚动及录像摘要复核通过。监控开启，授权有效，平台 OFFLINE，付费关闭。出口离线 302 样例通过，七项常驻服务健康，网页 HTTP 200。
- 无数据库迁移。仅在无在途场次时恢复前版 API、Collector 和出口快照，保留数据及文件。下一步等待自然直播核对 AT-001、003、012、054 的实播部分，尤其是实际跳转与整场回放。未人为制造实播断流。

## 2026-12-18 20:20 B 站下一场脱敏诊断

- 依据 [ADR-078](../../adr/ADR-078.md)，本场用户批准诊断及合规恢复，不扩大域名与权限，不付费，不超过四次顺序连接。20:20:03 首轮真实 LIVE 建场和自动触发成功。媒体出口拒绝 302，分类 PATH，未启动 FFmpeg。旧分类不能确定具体路径字符。
- 出口仅允许官方 HTTPS FLV，增加段内点号、非保留字符及后缀大小写兼容。拒绝路径穿越和二次解码。细分路径、域名范围、主机层级、端口与身份字段等固定原因。未记录签名、媒体地址或目标主机。重新发布出口时按数据库已用数初始化会话计数。Collector 仅对指定 B 站失败编号、同一凭证和绑定指纹、生效期内的新 LIVE 执行一次复核。事务内复查最新运行及租约，已使用的授权不能重放。
- 20:22:58 初次部署误用 BILI_ 前缀，20:23:46 第二次仍叠加旧配置，Collector 均未通过健康检查，发布退出 1。最后一次正常观测为 20:22:38。20:24:12 移除旧引用，改用 AUTO_RECORD_REVIEW_REDIRECT_RUN，20:24:21 监控恢复。其间无在录任务，无额外媒体请求。已增加两种配置名的回归覆盖。
- 20:24:21 第二轮复核得到 AUTHORITY。20:25:07 发布 path078-7_em6l6j/resume.yaml，沿用前两次计数。20:25:24 第三轮为 OUTSIDE_DOMAIN。20:26:04 仅追加 final-review.yaml 更新 Collector，未重启出口。20:26:26 第四轮为 OUTSIDE_DOMAIN。最后两次明确跳出允许的媒体域，未跟随，不能由此判定目标归属或用户权限。未更换取流线路。三次成功发布的 Compose 配置核验及 up --wait 均退出 0。
- 20:26:27 数据库和挂载目录只读复核，本场仍 LIVE，四次均在预检结束，无有效录制租约，无录像和 TS，实录 0 秒。七项服务健康。停止申请，不进行第五次连接。上场文件未改动。当前一次性编号已消费，后续无效，待无在录时随下次部署去除覆盖。无需迁移，回退保留数据库与文件，不能通过重启重置本场额度。
- 后端运行 `.venv/bin/pytest -q tests/test_bili_trial.py tests/test_auto_capture.py tests/test_recording*.py tests/test_tail*.py tests/test_archive_check.py --tb=short` 通过 221 项。新增套接字测试初次受沙箱权限阻止，使用本机临时套接字复验退出 0。最终配置回归 `.venv/bin/pytest -q tests/test_auto_capture.py` 12 项通过。七个 Python 文件 Ruff 检查、格式检查和 mypy 通过。临时 PG17 `PYTEST_ADDOPTS="-k 'auto_record' --tb=short" bash scripts/test_m1_pipeline.sh` 两轮均通过 11 项，82 项未选。真实 AT-001 开录、跨场封存及 AT-003 仍未通过。

## 2026-12-18 申明辉本场 302 对照与恢复回归

- 20:35:26 只读复核，账号有效，房间 LIVE，常态录制四次预检失败，无在途租约或本场已录媒体。最近两次本地出口分类为 OUTSIDE_DOMAIN。无法据此判断目标服务是否会返回可用媒体。
- POC-03 的 stage_b2.py 与常态 B 站都请求 getRoomPlayInfo。POC 的 live_recorder.py 按平台来源逐跳校验，最多五跳。DouyinLiveRecorder 的 spider.py 优先 Room/playUrl，回退 getRoomPlayInfo，播放地址交给 FFmpeg。正式版额外限定单层 bilivideo.com、只接受 302、三跳、整场累计四次。这里是代码对照，未启动其他录制器或复制其实现。
- [ADR-079](../../adr/ADR-079.md) 候选修复只调整 B 站常态取流、租约恢复和断流验收。仍只支持 HTTPS 443、带查询串的安全 FLV 路径和非 DRM AVC。拒绝私网和混合地址、失权、人工停止，保留旧媒体和缺口。没有切换 API 或启用 HLS。
- 合成集成测试从四条无媒体预检失败开始，最后一次已超过五分钟。错误复核编号无效，匹配后新代次以新 LIVE 重新取流，原记录保留。连续网络错误仍在三次重连后停止。扩展回归首次退出 1，旧试录桩不接受常态参数，已分离调用。
- 最终复测在 backend 下执行 `.venv/bin/pytest -q tests/test_bili_trial.py tests/test_auto_capture.py tests/test_recording*.py tests/test_tail*.py tests/test_archive_check.py --tb=short`，232 项通过，一条 Starlette 弃用警告。根目录执行 `PYTEST_ADDOPTS="-k 'auto_record or recording_reconcile or recording_tail or live_pipeline or bili or manual_stop' --tb=short" bash scripts/test_m1_pipeline.sh`，隔离 PG17 通过 46 项，47 项未选。8 个改动 Python 文件的 Ruff 格式、检查及 mypy 通过，退出码均为 0。
- 本机候选快照 `data/releases/auto079-nm5_1ucj`，Compose config --quiet 退出 0，无复核编号，未启用。待批准后再按本场状态确认是否仍可复核，禁止将本场授权转给其他直播。无迁移，回退只切换代码快照。

## 2026-12-18 申明辉 B 站双接口与换线

- 用户确认 [ADR-079](../../adr/ADR-079.md) 后，在 20:39:47 核对原场次 LIVE、无在录或有效租约，部署 f353801 和一次性复核编号。两服务健康，20:40:01 重新预检，出口 HTTP 404，未启动 FFmpeg。20:42:36 原场次 CLOSED，五条失败历史和原有文件全部保留。没有伪造补录。
- 20:44:41 新场次自动开录，20:45:24 实录分片 32999 ms。20:49:50 核验 45 个 TS 的清单、大小及摘要，四个已关闭 MKV 摘要匹配，首段 62999 ms 音视频双轨解码通过。此时仍为 f353801，本场没有用到新版备用接口。
- TS 264719～266999 ms 有间隔。对应已关闭 MKV 中 ffprobe 确认相邻视频 PTS 从 264679 跳至 266999 ms，音频包间隔最多 22 ms。TS 间隔不能直接算成录像漏录时长。旧版的第四个 MKV 止于 243000 ms，第五个始于 242999 ms，旧滚动清单的已确认 MKV 数停在四段。原 CSV 不变，新版对同一批已关闭文件只读验证，滚动和最终解析前 10 段一致，保留 301440～302999 ms 正向间隔。
- [ADR-080](../../adr/ADR-080.md) 实现按需使用备用播放接口、同场串行换线、失败分类与 MKV 边界处理。主接口始终负责房间身份及权限复核。备用接口实际可用性待平台自然触发，不主动断流。通过相同的 NETWORK 恢复类别兼容现有手停操作，404/410 细分为 NOT_FOUND。
- `cd backend && .venv/bin/pytest -q tests/test_bili*.py tests/test_config.py tests/test_auto_capture.py tests/test_recording*.py tests/test_tail*.py tests/test_archive_check.py --tb=short` 退出 0，281 项通过，一条 Starlette 弃用警告。`bash scripts/test_m1_pipeline.sh` 退出 0，隔离 PG17、假平台和真实 FFmpeg 的 96 项集成测试全部通过。含线路 404、次线路网络失败后备用接口成功、重复回调单次录制、重新取址、拒绝访问与中断恢复。真实断流和 AT-001、053、054 全量验收仍待证据。
- 本机基础环境缺少 Playwright，使用锁定的 `uv run --offline --isolated --frozen --extra browser mypy`，修正两处测试协程的类型后，12 个文件通过。Ruff check 与 format --check 退出 0。模拟 BrowserContext 校验两接口固定路径、房间号、重定向禁用、16 次正常和异常响应及会话关闭，退出 0。
- 新候选快照 `data/releases/auto080-a_fje52c` 以 f353801 挂载版本为基线，Collector 更新 9 个模块，auth-egress 只更新媒体出口。Compose config --quiet、10 份挂载文件摘要、断网只读容器导入和配置检查均退出 0。新配置去除复核编号。无数据库迁移。回退时移除 release.yaml，保留 auto079 的 resume.yaml，不再载入已使用的 review.yaml。
- 新场次的原始文件保持原状。单独在 `data/recovery/b1e24df1-goVRLe` 保存已关闭 MKV 的 MP4 播放副本、摘要及列表，目录 0700，未加入 Git。FFmpeg 用 -c copy 保留音视频，逐段 -xerror 解码。独立副本不更改工作台时长或数据库封存状态。

## 2026-12-19：2026-12-18 20:20 场次历史阻塞处置

- 本场在四次预检失败后已经停止，授权复核次数全部消费，实录 0 秒且没有媒体或有效录制租约。结论和原始记录保持原状，不重开本场，不将历史失败改写为实播通过。
- 当时造成阻塞的固定 CDN 域名和整场四次连接规则，已分别由 [ADR-079](../../adr/ADR-079.md)、[ADR-080](../../adr/ADR-080.md) 的受信来源链、备用播放接口和串行换线替代；自动续录次数及部分时间窗口限制又由 [ADR-106](../../adr/ADR-106.md) 取消。该失败继续作为历史证据缺口保留，但不再计作当前阻塞。
- 后续 B 站自然场次按现行规则重新取得真实开录、封存和回放证据，本场不用于替代新版本的验收。M1-02 仍为 `in_progress`，依据是其他尚未闭合的真实场次、生产容量和长时稳定性条目。
