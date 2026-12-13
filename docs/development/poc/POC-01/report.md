# POC-01 本地合成流录制与故障恢复报告

- 任务：POC-01
- 日期：2026-12-13
- 记录基线：`89c0579d6894e9df05e879b9ffee5a1266de35ac`
- 关联架构：ARCH-10、11、14、18～22、26、27、40、67、71～73、76、78、80、81、83
- 关联验收：CAP-03、CAP-04、CAP-06、AT-002、AT-003
- 授权范围：本机 loopback HTTP HLS、FFmpeg/FFprobe、合成媒体、临时 SQLite、Docker linux/arm64 容器、本机 Google Chrome
- 明确未做：真实平台、真实凭证、真实 ASR/搜索/付费接口、正式 PG17 schema、72 小时长跑

## 1. 结论

POC-01 的主要门禁已完成，任务可记为 **PASSED（合成媒体、linux/arm64 容器范围）**。真实平台、linux/amd64、72 小时长跑仍按后续任务范围保留，不用本报告冒充已验证。

| 验证项 | 结论 | 实测依据 |
|---|---|---|
| MKV stream copy 与关键帧分片 | **PASS** | 5 路各 3 片；前两片均为 `60.000s`，首视频包均为关键帧；ffprobe、全解码和 SHA-256 均通过 |
| 30 秒音频旁路 | **PASS** | 16 kHz、单声道、PCM16；常规片 `29.951～30.016s`，尾片 `0.086～28.076s` 按实际样本数计算 |
| 音频输出阻塞隔离 | **PASS** | 拒绝带 FIFO 风险的同 FFmpeg 音频输出；改为单上游 6 秒 TS spool + 独立音频 worker。阻塞、kill、18 秒积压时主录像 PID 均不变 |
| 5 路并发与后处理隔离 | **PASS（合成范围）** | 5 个 session、15 个 FFmpeg 进程；模拟后处理 SIGSTOP 时 5 路均继续录制 |
| FFmpeg/网络/Supervisor/容器故障 | **PASS（arm64）** | 真实 `docker stop/start` 退出 0、`SIGKILL` 退出 137；6 个 run、唯一编号、无覆盖/重叠，最终无 ACTIVE 子进程 |
| PTS、RecordingRun、RecordingGap | **PASS（POC 范围）** | SIGKILL 后 gap `3.733s`；14.014 秒断流映射为 `14.000s` gap；重启源从最新 HLS 片开始，未观察到重复区间 |
| 浏览器播放与定位 | **PASS** | 派生 H.264/AAC MP4 `121.432s`；HTTP Range 206；Chrome `seek=15.000s`、`readyState=4` |
| 媒体封存至模拟 ASR 可用 | **PASS（模拟范围）** | Host 最低延迟 `309.54ms`；容器 6 秒 spool 的完整 30 秒任务正常中位数 `6.423s`，故障场景最大 `8.429s`；未调用真实 ASR |

## 2. 测试设计

每个通道使用独立 `testsrc2` 画面、不同颜色边框和不同 sine 频率，由独立 FFmpeg publisher 实时生成 2 秒 HLS 片，时长上限 360 秒。ASCII 文字标签没有采用，因为本机 FFmpeg 9.1 构建不含 `drawtext`；FFmpeg 9.1 的 `testsrc2` 也没有 seed 选项，因此 fixture manifest 明确记录 `seed: null`，并用边框颜色、频率和文件 hash 标识通道。

录像侧使用参数数组启动 FFmpeg，不经过 shell：

- 主路：HLS 输入 → `-c copy` → Matroska segment muxer → 目标 60 秒、`break_non_keyframes=0`。
- 音频旁路：同一上游 FFmpeg 以 stream copy 输出 6 秒 TS spool；独立音频 worker 只读取本地已封存 spool → 16 kHz/单声道/PCM16 WAV → 30 秒任务。
- 重连：独立 RecordingRun；HLS `live_start_index=-1` 避免默认回看三片造成重启重复录制。
- 进程：每个子进程使用独立新会话/进程组；记录 pid、pgid、启动时间和路径 marker。
- 恢复：FFmpeg SIGKILL 或 Supervisor SIGKILL 后，重新检查实际进程身份，再终止旧进程组并新建 run。
- 文件一致性：ffprobe、视频包首末 PTS、首包关键帧、全文件解码、大小和 SHA-256 均实测。

## 3. 五路并发结果

正式并发窗口为约 153 秒采样窗口，包含启动、录制和封片收尾。5 路录像均成功形成独立 session、run、video/audio segment 和 gap 记录。

| 通道 | MKV 时长（秒） | WAV 数量 | 音频尾片（秒） | 完整性 |
|---|---|---|---:|---|
| ch01 | 60.000 / 60.000 / 27.933 | 5 | 28.076 | 全部通过 |
| ch02 | 60.000 / 60.000 / 29.933 | 6 | 0.086 | 全部通过 |
| ch03 | 60.000 / 60.000 / 31.933 | 6 | 2.070 | 全部通过 |
| ch04 | 60.000 / 60.000 / 33.933 | 6 | 4.076 | 全部通过 |
| ch05 | 60.000 / 60.000 / 35.933 | 6 | 6.081 | 全部通过 |

所有 15 个 MKV 首视频包均为关键帧，所有 ffprobe 成功，所有全文件解码退出 0，5 路均未检测到 segment PTS 重叠。Matroska 的 `format.duration` 在 `-copyts` 下是累计结束位置而不是单片时长；报告和机器证据使用视频包首末 PTS 计算真实单片时长，避免把第二片误记为 121 秒。

封片延迟以“对应源 HLS 片完成 mtime → 输出 MKV mtime”测量，共 15 个样本：

| 指标 | 实测 |
|---|---:|
| 最小 | 2008 ms |
| 中位数 | 3136 ms |
| P95 | 4052 ms |
| 最大 | 4070 ms |

该延迟包含 2 秒源 HLS 片聚片、文件系统和 mtime 粒度影响；不是真实平台延迟承诺。

## 4. 资源测量

每 2 秒采样一次，共 76 个样本；聚合 5 个 source publisher、5 个录像 FFmpeg、5 个音频旁路 FFmpeg，合计最多 15 个 FFmpeg 进程。

| 指标 | 平均 | P95 | 峰值 |
|---|---:|---:|---:|
| FFmpeg CPU 总和 | 60.7% | 67.4% | 181.1% |
| 等效逻辑核 | 0.607 | 0.674 | 1.811 |
| FFmpeg RSS 总和 | 305.9 MB | 337.7 MB | 370.0 MB |
| 数据根目录写入速率 | 1.312 MB/s | 1.865 MB/s | 1.888 MB/s |
| loopback HTTP 字节速率 | 1.158 MB/s | 1.449 MB/s | 1.671 MB/s |

主测试数据根目录从约 3.95 MB 增长到 207.81 MB；1510 次 loopback HTTP 请求共传输 185,184,284 字节，HTTP 错误响应为 0。网络值是受控 HTTP 服务实际发出的 body 字节，不是宿主网卡计数器。该宿主资源阶段最初使用独立音频拉流，因此约等于两倍合成源码率；后续容器候选已收敛为只保留一个上游 HTTP 连接。

资源数据仅代表 Apple M2、8 核、16 GiB 的本机合成负载，不能直接外推真实平台码率、解密、重封装或容器资源限制。

## 5. 音频旁路与阻塞隔离

同一 FFmpeg 多输出的测试将音频写向一个打开但永不消费的 FIFO：

- 进程在 12 秒注入期内仍存活，但视频文件从 0 字节起没有再增长。
- 12 秒结束前产生 0 个 MKV 片，证明音频输出阻塞可拖住同一 FFmpeg 的视频输出。
- 结论：不能采用“同一 FFmpeg 多输出”作为录像/音频隔离方案。

独立旁路测试同时启动录像监督进程和独立音频 FFmpeg；音频写向阻塞 FIFO 14 秒：

- 音频 writer 保持阻塞。
- 录像 PID 保持存活。
- 停止后得到 `17.933s`、可解码、关键帧起始的 MKV。

容器候选进一步收敛为：

1. 每路只有一个 FFmpeg 连接上游媒体，同时 stream copy 输出 60 秒 MKV 和 6 秒 TS spool。
2. 独立 Python 音频 worker 只读取本地 TS spool，按 5 个完整 6 秒片生成 30 秒 PCM16 WAV。
3. worker 被 SIGSTOP、SIGKILL 或积压时，上游 FFmpeg 与录像 PID 保持不变；worker 恢复后从磁盘 spool 补处理，不重复 task。

三个容器故障场景均只有一个进程包含 `http://source:8080`，证明没有额外上游媒体连接。技术方向已由用户批准并记录于 `docs/adr/ADR-013.md`，状态为 `accepted`；ARCH-01～84 的业务约束不变。

## 6. 故障注入与时间映射

| 场景 | 实测结果 |
|---|---|
| FFmpeg SIGKILL | 监听到 `EXIT_-9`，2 秒退避后新 run；截断片恢复为 `4.267s`，新 run 产出 `11.933s`，gap `3.733s` |
| HTTP 断流 14.014 秒 | 同 session 产生多次重连尝试，14 秒后恢复；PTS 映射 gap `14.000s`，精度标为 `measured_source_pts` |
| Supervisor SIGKILL | 父进程死亡后 FFmpeg 孤儿仍存活；重启后按 pid/pgid/启动时间/路径识别并终止，随后新 run 接管 |
| 重启后残留 | 最终 active process 为 0；无 FFmpeg、Supervisor 或 headless Chrome 残留 |
| 异常 MKV | 原文件截断至 82%；ffprobe 可部分读取，FFmpeg remux 后得到 `49.130s` 可探测文件，原始损坏文件保留 |
| Session/run | 所有恢复保持同一 live session，以新 recording_run 表示不连续；不覆盖旧文件或 run |

初始测试使用 HLS 默认回看三片时，孤儿接管出现约 3.9 秒重复媒体。正式实现增加 `live_start_index=-1` 后重跑，前 run 结束 PTS 与新 run 起点不再形成重复覆盖。该发现必须保留在 M1 回归用例中。

## 6.1 真实容器恢复门禁

独立容器镜像基于 `python:3.12-slim-trixie@sha256:d85015f061f0c189e6cc615135bf107d344b9eedcfaaf9d13c45aca0377c6a35`，安装 Debian FFmpeg 7.1.6；以 UID/GID `10001:10001`、只读根、`cap-drop=ALL`、`no-new-privileges`、CPU/内存/PID 限制和 Docker `internal` 网络运行。本次门禁测试镜像 ID 为 `sha256:bd55c49b...01adbbe`。

| 场景 | 实测 |
|---|---|
| 正常 `docker stop/start` | stop 退出码 0；Collector 在 30 秒 grace 内清理 FFmpeg；重启后 PID 1 start ticks 改变，创建 run 1，PTS gap `2.067s` |
| 异常 `docker kill --signal=SIGKILL` | 容器退出码 137、非 OOM；重启扫描旧 ACTIVE 记录为 `STALE_FOREIGN_NAMESPACE`，不按复用 PID 发信号；run 2 截断片恢复，随后 run 3 继续 |
| 源流中断 | 暂停 source 16.63 秒并同时停止 Collector；恢复后同 session 创建 run 5，PTS gap `24.667s` |
| Run 编号 | `0,1,2,3,4,5` 唯一；每个 run 独立目录，无同名覆盖 |
| 封存文件 | 9 个 MKV；SHA-256 全部与 DB 一致，ffprobe 全部成功，全解码全部退出 0 |
| 时间映射 | 5 个 gap：`2.067 / 4.067 / 6.467 / 6.067 / 24.667s`；无 segment 重叠 |
| Manifest | 9/9 segment 在 DB、manifest 和磁盘一致；无缺失、无 DB 外 manifest 项 |
| 进程退出 | 最终 ACTIVE process = 0；旧异常命名空间记录全部非 ACTIVE；Docker 测试容器、卷和网络清理后均无残留 |
| 单路上游 | normal、audio block、audio kill、audio backlog 阶段包含源 URL 的 FFmpeg 均恰好 1 个 |

容器主 session 的小段视频时长包括完整 60 秒片和各次停止形成的真实尾片，因此不会再用“所有文件都必须是60秒”错误判定；关键看完整片边界、PTS overlap 与 manifest 完整性。

## 7. 音频尾片与模拟 ASR 可用延迟

主测试中每个音频文件均由 `wave` 读取实际帧数，时长由 `sample_count / 16000` 计算，不使用序号乘固定长度。5 路最后一片均小于 30 秒。

独立延迟实验中，音频任务 spool 只做以下动作：

1. 等待 WAV 大小稳定且可被标准库 `wave` 正常读取。
2. 校验 16 kHz、单声道、PCM16，单文件不超过 31 秒。
3. 计算 SHA-256，写临时任务 JSON 后在同一目录原子 rename。
4. 记录“文件封存 mtime → 模拟 ASR 任务可见”的延迟。

实测：

- 29.951 秒片：`309.54ms`。
- 6.060 秒尾片：`29.78ms`。
- 两片均生成 task descriptor；`provider_called=false`。

容器单上游 6 秒 spool 候选实测：

- 7 个正常完整 30 秒任务：可用延迟最小 `4.474s`、中位数 `6.423s`、最大 `6.661s`。
- 音频 worker SIGSTOP 18 秒：首个 30 秒任务延迟 `7.817s`，主录像 PID 不变。
- 音频 worker SIGKILL 后重启：首个任务延迟 `6.477s`，主录像 PID 不变。
- 音频 worker 离线积压 18 秒：首个任务延迟 `8.429s`，恢复后补处理，主录像 PID 不变。
- 所有容器 audio task 的 WAV hash、16 kHz/单声道/PCM16、sample count 和 RecordingRun 映射均通过。

因此 6 秒中间 spool 相对 30–90 秒总体目标只增加个位数秒；当前不需要进一步缩短中间媒体片。若未来收紧到 30 秒端到端硬上限，再评估 2 秒 spool 的 I/O 与文件数成本。

该结果不包含真实 ASR 请求、排队、供应商限流或计费，只证明媒体封片到模拟任务可领取的本地路径有界。

## 8. 播放与定位

从 ch01 的两个完整 MKV 片派生 H.264/AAC MP4，时长 `121.432s`。受控 HTTP 文件访问返回：

- `Range: bytes=0-1023`
- HTTP 206
- `Content-Range: bytes 0-1023/13683131`

本机 Google Chrome 158 加载页面后：

- 元数据时长：`121.432s`
- seek 目标与实际 `currentTime`：`15.000s`
- `readyState=4`
- 截图保留于 `evidence/chromium-seek.png`

浏览器自动加载由外部 Chrome 阶段执行；Codex 宿主禁止从后台脚本子进程直接启动 headless Chrome，因此实际证据采用独立 Chrome 调用和本机回环 beacon 回传，未使用桌面播放器替代。

## 9. 验收状态

| ID | 状态 | 说明 |
|---|---|---|
| CAP-03 | PASS（合成范围） | 5 路并发，录制独立，AI/后处理阻塞不阻断录像 |
| CAP-04 | PASS（linux/arm64） | 真实容器 stop/start、SIGKILL、源中断、manifest、PTS/gap、进程树与异常文件恢复均通过 |
| CAP-06 | PASS（本地派生范围） | Range 206、Chrome 播放和 seek 有实际证据 |
| AT-002 | PASS（合成范围） | 5 个独立 session/run/segment 可分别定位；未实现正式 UI |
| AT-003 | PASS（合成与容器范围） | Host 断流 gap 14 秒；容器源中断 gap 24.667 秒；均同 session、新 run、无重复区间 |

## 10. 必需后续

1. M1-02 按 ADR-013 实现单上游、6 秒有界 spool、独立音频 worker、PTS/Run/Gap/Runtime Epoch 恢复。
2. 将 PTS 真实时长、`live_start_index=-1`、runtime epoch/PID1 start ticks、manifest 幂等和恢复扫描列入 M1 回归。
3. linux/amd64、磁盘写满、Spool 容量/长期背压和 72 小时由 M2-04/M5-03/M5-04 门禁验证。
4. 真实平台源协议、编码变化、签名 URL 和限频由 POC-03/M1 的独立授权验证完成，不得沿用本次合成结论冒充已通过。

## 11. 复现与清理

主脚本：

```bash
./scripts/poc01_reproduce.sh /tmp/finintel-poc01-full
```

容器恢复门禁：

```bash
./scripts/poc01_container_gate.sh /tmp/finintel-poc01-container
```

工程检查：

```bash
./scripts/poc01_code_checks.sh
```

实际结果为 Ruff check/format、mypy strict、pytest 17 项和 unittest 17 项全部通过。

原始契约回归：

```bash
env PATH="$PWD/.venv-poc-00/bin:$PATH" sh scripts/ci_contracts.sh
```

如果宿主不能从脚本后台子进程启动 Chrome，可先运行：

```bash
cd poc/POC-01
PYTHONPATH=. python -m finintel_poc01.browser_stage \
  --output /tmp/finintel-poc01-full
```

然后在另一终端按 `raw/browser-request.json` 直接启动 Chrome，加载其中的 `page_url`。媒体大文件保留在临时输出目录，仓库仅提交 hash、ffprobe、截图和结构化证据。清理时只删除本次明确的临时输出目录；测试没有正式数据库迁移或生产数据变更，回滚为撤销本任务 Git 提交。

## 12. 证据索引

- `evidence/summary.json`：完整机器汇总。
- `evidence/environment.json`、`environment.yaml`：环境与授权。
- `evidence/fixture-manifest.json`：fixture 参数、源 playlist/片 hash。
- `evidence/segment-table.csv`：run、PTS、时长、关键帧、样本数、大小和 SHA-256。
- `evidence/resource-samples.jsonl`、`performance-summary.json`：资源原始与统计。
- `evidence/seal-latency.json`、`seal-latency.csv`：封片延迟原始样本。
- `evidence/multi-output-block.json`、`independent-audio-block.json`：旁路隔离。
- `evidence/child-kill.json`、`network-outage.json`、`supervisor-orphan.json`、`truncated-recovery.json`：恢复。
- `evidence/simulated-asr-availability.json`、`simulated-asr-tasks.jsonl`：模拟 ASR 可用延迟。
- `evidence/playback.json`、`range-check.json`、`chromium-results.json`、`chromium-seek.png`：浏览器证据。
- `evidence/chromium-direct.stderr.log`、`chrome-nested-launch-failure.stderr.log`：成功直接 Chrome 与宿主嵌套启动限制的原始日志。
- `evidence/ffprobe-main/`、`ffprobe-fault-rerun/`：原始 ffprobe 与视频包 JSON。
- `evidence/container-gate/`：容器 trace、镜像 digest、manifest、分段/gap、WAV task 校验、最终进程状态和清理证据。
- `evidence/contract-regression.txt`、`unit-tests.txt`、`code-checks.txt`、`acceptance-assertions.txt`、`security-scan.txt`、`process-cleanup.txt`：回归、安全与清理检查输出。
- `evidence/MANIFEST.sha256`：除清单自身外的证据文件 SHA-256。
