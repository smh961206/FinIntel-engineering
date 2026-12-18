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
