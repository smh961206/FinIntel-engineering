# M1-02、M1-04 直播断流和续录回看

## 现场和边界

见[首场记录](closeout-audit-20261229.md)。本机 2026-12-29 的 B 站 d00eda60。跨轮交付时间差 40.512 秒，索引估算 46.508 秒。第二轮内收件间隔 7.715 秒，封存核实双轨断点 7.675 秒。三个时钟不能互相替代。第一轮最后交付到发现配置变化为 19.198 秒，当时建立连接的收件间隔暂估已达 24.291 秒，说明读完至交付还有约 5 秒本地等待。同期多次数据库巡检超时，无法据此确定哪条 SQL 或上游故障负责。旧版内存双轨流持续送包，检查等待 5.1 秒，尚有 5850 字节缓冲时报 MediaStalled。旧轮录像直至 21:52:50 才登记。01:25 处实际解码一秒，视频 25 帧、音频 47 个输出包。

## 本轮 GitHub 调研，2026-12-29

检索 streamlink RingBuffer、mediamtx recordstore。比较连续送帧时消费者卡顿、切换配置、旧片等待归档时定位。只借鉴思路，未复制代码或引入依赖。

- Streamlink 8.7.0，核对[发布记录](https://github.com/streamlink/streamlink/blob/ce38c8419c123822da67cd5c13b9f614a146526e/CHANGELOG.md)、[读取实现](https://github.com/streamlink/streamlink/blob/ce38c8419c123822da67cd5c13b9f614a146526e/src/streamlink/stream/wrappers.py)和[缓冲测试](https://github.com/streamlink/streamlink/blob/ce38c8419c123822da67cd5c13b9f614a146526e/tests/test_buffers.py)。12 月 27 日发布，含近期安全修复记录。独立线程填充有界缓冲，读者先消费已到数据，覆盖空读超时、满写阻塞和关闭。这里用 asyncio 已有有界流和完整标签校验，保留身份检查及背压，避免每路额外线程。
- MediaMTX [配置维护记录](https://github.com/bluenviron/mediamtx/commit/829d503d1419ccc69cc2473e8255241580420e65)、[回放实现](https://github.com/bluenviron/mediamtx/blob/829d503d1419ccc69cc2473e8255241580420e65/internal/playback/on_get.go)、[回放测试](https://github.com/bluenviron/mediamtx/blob/829d503d1419ccc69cc2473e8255241580420e65/internal/playback/on_get_test.go)。该提交仍有参数验证维护，未核实最新发布版本。按时间定位完整片段，配置不兼容或后续片头不完整时停止拼接。沿用本机已核验的 HLS 分片和独立解码窗口，不附加 Go 服务、额外上游或全场转码。

## 实施选择

只处理本地假超时、配置变化交接、恢复耗时、待登记前缀及诊断。按 AT-003、CAP-04、UI-038 验证持续送帧、真正停流、同场新鲜观测、手停、不可越权跨场、已关闭前缀及正式归档接替。实际性能和双平台自然重连仍需新样本。禁止改写旧场次。

## 断点拆解与修复

- 21:48:05.201 左右最后交付旧轮媒体。约 19.198 秒后遇到不同视频配置，无法在原解码器直接续拼。至旧轮结束又约 9.8 秒，随后约 9.2 秒启动新轮，2.3 秒后交付新媒体。跨轮包含本地等待、超时与换线、结束旧轮、重新取流，不等同于某一条网络请求阻塞。不能把各时钟的间隔相加。
- [ADR-335](../../adr/ADR-335.md) 复用 asyncio 有界接收流。本地阻塞超过 50 毫秒并跨过期限才尝试短读，重复时间戳、脚本和半包不能无限延长。连续送帧中守卫等待 5101 毫秒，370 个媒体标签完整读出。真正停流仍切换。只降低失败的后台巡检重试频率，未定位单条慢查询，也没有证明真实负载下延迟降幅。
- 首次自动配置切换省去额外退避。只暂存同场重连已开的连接及媒体之前的至多 32 个、合计至多 1 MiB 的头标签。新的录制轮次重验身份和租约、从关键帧恢复视频，未领取的连接最迟 15 秒关闭。仍可能受身份轮询、结束旧轮、取流失败及关键帧间隔影响。
- 新版停滞由已发布上界和 FLV 媒体时钟限定，空等至少一秒且已发布跨度不超过源跨度一秒才换算。用本场数据离线计算，预约终点由 397838 毫秒改为 382107 毫秒，差 15731 毫秒。这是索引估算的变化，不代表补回了录像。保留旧版核验方式和原证据。诊断新增本地最长等待、重连接通耗时、发生配置变化的轨道和是否复用连接。
- 旧窗口只有在清单就绪、预约有效、期限内且分片校验通过时才可读。最多检查最近 128 轮待归档记录。实时窗口、历史有限清单和正式归档分开，正式归档完成即接替。没有闭合的尾片、真实断流和已撤销片段不提供回看。

## 2026-12-29 离线验证

- backend 下运行 `python -B -m pytest -q --tb=short tests/test_{flv_reconnect_boundary,input_reservation,recording_prefix,bili_trial,auto_capture,recording_rolling,flv_continuity,openapi_contract,playback_evidence,archive_hls,notice_live}.py`，502 通过。Ruff 与 mypy 通过，覆盖本次 15 个后端文件。实际运行使用虚拟环境和测试路径。
- 复用 `scripts/test_m1_pipeline.sh` 的临时 PG17 初始化和释放流程，运行 `pytest -m integration` 的 test_active_flv_can_switch_input_in_same_live_session、test_deferred_archive_commits_old_run_while_next_run_is_recording、test_live_window、test_input_reservation_pg.py、test_open_flv_stall_releases_egress_and_recovers_same_recording，12 通过，含模拟双平台、旧地址撤销、正式归档及真实合成流。
- apps/web 下 `pnpm exec vitest run --maxWorkers=2 src/pages/live/Playback src/pages/live/RecordingNotice.test.tsx src/pages/live/playbackTime` 共 144 通过，含 85 秒定位、86 秒原位接替及返回直播。Prettier、ESLint、api:check、docs:check（8 项）、独立快照 pnpm build 均退出 0。构建保留大块提示。
- 本机临时 Chrome 使用候选静态包，`backend/.venv/bin/python -Bu apps/web/scripts/test_live_lookup.py --hls-only` 退出 0。确认 HLS 直播拖动及续录时 8.5 秒旧片定位解码、返回直播。扩展 `--player-only` 退出 1，320 像素宽「更多播放选项」遮住双行字幕，前一发布包 2ded0886 对照复现。此项独立于本次恢复问题，保留原断言，未改交互。未访问真实平台或发起付费任务。

## 本机发布与待验

主线提交 `9c3100d5`。2026-12-29 北京时间，持本机发布锁逐服务复核运行目录、摘要、回退包及主线 `backend/.venv/bin/python -B scripts/check_live_recovery.py --service <服务名>`，每次在切换前再次检查，均无受保护对象。以实际运行内容为底，只增补本次相关文件，逐个执行 Compose `up -d --no-deps --no-build --pull never --wait`。只读核对挂载、镜像、启动时间、重启次数、同项目其他八个实例，退出 0。

| 服务 | 启动时间 | 证据 |
|---|---|---|
| API | 22:25:35 | 350 个文件，契约及应用工厂通过。22:27:41 并行发布以此版本为底，仅变更三个总结与运行任务文件，最终实例 9e0723346ef3 保留本次四个源码文件和契约 |
| Web | 22:26:31 | 24e7038031f4，HTTP 核对 51 个静态资源、17 个页面入口，未认证检查符合预期 |
| Scheduler | 22:28:25 | d15ffa75bbf3，保留并行任务交付修复，348 个文件核对一致 |
| Collector | 22:29:11 | a46fd44826f1，343 个文件核对一致。22:29:00 切换前及 22:29:17 切换后四类保护均为空 |

22:29:43 复查无受保护对象，九个常驻实例、四个服务的运行文件及健康接口通过。最终四个实例重启数均为 0。22:29:46 至 22:29:51，抖音和 B 站各三个启用监控的账号均有新版启动后的成功记录，均为 OFFLINE。回退和核验清单在本机 `data/releases/live-resume-9c3100d5/`。API 后续版本在 `data/releases/summary-recovery-d814bf2c-r2/`，回退须保留并行修改。无迁移、未改写原场次，本轮未切换 Worker。

M1-02、M1-04 保持在验。下一次自然发生续录时按两平台分别核对等待、连接复用、首个有效音视频时间、跨轮缺口及旧片定位和正式归档接替。无新实播样本，不认定已消除所有断流或达到特定恢复时延。
