# M1-02 双平台录制与回放复核

2026-12-20，代码 `5706d9a`，关联 [ADR-146](../../adr/ADR-146.md)、AT-001、AT-003、UI-007。复核对象为[上场抖音录像](douyin-long-live-20261220-1659.md)。状态为已部署，专项离线及历史媒体验证通过，新版双平台自然开播验收仍待进行。

## 结果

| 关注项 | 实际核验与边界 |
| --- | --- |
| FLV 首次 DNS 失败 | 两平台临时解析后恢复、跳转链共享重试次数、超期、非公网及永久错误已覆盖。上场的 DNS_FAILED 无详细 errno，仍无法证明是 EAI_AGAIN。 |
| HLS 清单卡住 | 隔离 PG17、媒体出口套接字和 FFmpeg 测试中，分别模拟两平台 FLV 返回 DNS_TEMPORARY_FAILURE，HLS 首片后清单请求挂起，旧请求取消后恢复清单。两场均只重读一次，单次运行原件与按清单顺序拼接的全部 TS 字节一致。 |
| 跨协议交接 | 覆盖清单持续挂起、同序号续接、临时刷新、同场切回 FLV、连续三次停顿及空首片重试。新旧窗口的续接原因与精度一致。历史索引只把 95152～95834 毫秒列为续录估算间隔。上次实际接收间隔约 14.165 秒，源端缺失时长仍未知。 |
| 56 毫秒片界 | 已关闭场次 `bd554530-a11a-4a90-a29f-51a653f49ae6` 只补登了 336018～336074 毫秒音频连续证据及审计。回放索引确认该处可衔接，跨协议断流仍保留。2 次运行 8 片，已登记视频 443697 毫秒，时间轴 444435 毫秒，连续播放清单按 2 片、6 片分组。 |
| WebUI 跟随 | Chrome 在本机临时合成页面使用同一发布构建。6 秒前后播放器从 5.594 秒推进至 11.929 秒，时间轴止于 12.056 秒，ended 为真。模拟直播在第 10、15 秒进入 RETRY_WAIT，第 20 秒出现新窗口。页头从录制中切到等待自动重试，再回录制中。无需点击，播放器恢复到直播，媒体时间从 46.776 秒继续至 54.195 秒，保留 682 毫秒断流标记。首次测试夹具未填 health.at，补齐后重跑。正式页面要求本地密码，未读取密码，未在已登录浏览器重播真实场次。 |
| FLV 尾部重播 | 只读核验 20895721 字节原件和 6 个 MKV 摘要。在临时目录使用修复版 FlvTimeline、FFmpeg 双输出及 ffprobe 逐包 SHA-256 比对。第一组含不同视频，保留并重基。后两组共 26 个视频和 34 个音频重复标签仅在派生输入省略。6251 个视频包和 8138 个音频包的载荷及顺序均与保留部分一致，双轨 DTS 严格递增。首次 null 输出报告视频 DTS 取整告警，使用 `-fps_mode passthrough -enc_time_base:v demux` 后 6 片双轨解码无报错。历史原件和归档未重写，原历史归档仍包含源端重复。 |

## 验证命令与范围

下列最终检查均退出 0。代码提交前按 `793e311` 加本次差异制作隔离快照，排除其他开发中的变更。后续并行提交 `14849fa` 在新快照中另做定向回归。

- backend 运行 `.venv/bin/python -m pytest -q --tb=short -m 'not integration' tests`，1027 通过、229 未选，存在 Starlette 弃用警告。改动范围 Ruff check 和 format 检查通过。移除测试中多余的类型忽略后，`.venv/bin/mypy src tests/test_{archive_hls,media_discontinuity,hls_input,flv_timeline,flv_egress_recovery}.py` 检查 217 个文件通过。
- 根目录运行 `bash scripts/test_m1_pipeline.sh`，临时内存 PG17 与本地 FFmpeg 集成 177 通过。再新增两平台组合故障，运行 `PYTEST_ADDOPTS="-k 'dns_failure_then_hung_playlist or deferred_archive_commits or live_playback'" bash scripts/test_m1_pipeline.sh`，4 通过、175 未选。其中 2 项为重复核验。正式库未迁移。
- apps/web 运行 `node scripts/generate-api.mjs --check`、`pnpm run typecheck`、改动范围 ESLint 和 Prettier、`pnpm exec vitest run --maxWorkers 1`，21 文件 323 项通过。模拟 DOM 的媒体方法有未实现提示，实际 Chrome 解码另测。运行 `pnpm exec vite build --outDir <隔离目录>`，有大于 500 kB 的包体提示。
- 正式 API 使用 `python -m finintel.recording.media_gap_audit <本场ID>` 预览，确认只增加一处边界证据后按同一场次执行 `--apply`。随后运行 `python -m finintel.recording.archive_check <本场ID> --require-disconnect`。额外调用只读 playback_index、metrics 和 archive_program 核对真实分组。
- 并行发布后在 `14849fa` 运行 `.venv/bin/python -m pytest -q tests/test_{flv_egress_recovery,flv_timeline,hls_input,archive_hls,recording_acceptance,recording_read,media_discontinuity,douyin_route_selection,bili_sources}.py --tb=short`，220 通过。

## 部署与下一场

每次服务更新前只读检查两平台会话、监控、未结束运行、待封存和租约，均为空，未使用申明辉豁免。基于原服务快照分服务构建，禁网导入成功。核对 Compose 只改变目标镜像和只读源码后分别执行 `up -d --no-deps --no-build --pull never --wait`，核验健康与文件摘要后原子切换 Web 入口。未操作整栈。构建标签 `adr145-continuity` 和目录 `continuity145` 早于最终 ADR 编号，内容对应 `5706d9a`。并行的主机策略后续使用 `hosts144-14849fa` 挂载出口与采集器。17:56 重新核对出口 1 个、采集器 14 个、API 11 个文件及 Web 入口，摘要一致，抖音轮询开启且错误数为 0。B 站监控保持关闭。回滚按 ADR-146 执行，需同时保护后续独立变更。

下一项为抖音自然开播，记录实际开播、首次 LIVE、首个 FLV 请求、第一份媒体、逐段增量、断流恢复和正常下播终点。B 站另场按同一口径复验。用户未记录真实时间时只报告系统可测区间。保留 M1-02 长稳和多路验收门槛。

## 文档检查边界

在 `14849fa` 仅加入本次文档的快照中，`scripts/validate_final_design.py` 的历史 ADR 索引检查退出 1，ADR-122、131、132、133 的索引修整还在并行工作区中。仅规范 ADR-144 的状态栏格式，审批状态保持 accepted。按工作区跟踪文件和已登记新增文档制作隔离副本，含并行的索引与校验器改动，排除密钥、数据和未登记的独立 ADR-145 草稿。修正临时复制脚本的中文路径转义后，运行 `backend/.venv/bin/python scripts/validate_final_design.py` 退出 0，56 个任务无环、195 个验收及 POC 标识、145 份已登记 ADR。并行修改没有纳入本次提交。
