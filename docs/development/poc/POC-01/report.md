# POC-01 本地合成流录制与故障恢复报告

- 任务：POC-01
- 日期：2026-12-13
- 记录基线：`89c0579d6894e9df05e879b9ffee5a1266de35ac`
- 关联架构：ARCH-10、11、14、18～22、26、27、40、67、71～73、76、78、80、81、83
- 关联验收：CAP-03、CAP-04、CAP-06、AT-002、AT-003
- 授权范围：本机 loopback HTTP HLS、FFmpeg/FFprobe、合成媒体、临时 SQLite、本机 Google Chrome
- 明确未做：真实平台、真实凭证、真实 ASR/搜索/付费接口、正式 PG17 schema、72 小时长跑

## 1. 结论

POC-01 的合成流主路径已完成，但任务整体只能记为 **IN_PROGRESS / PARTIAL_PASS**，不能提前记为完整 PASS。

| 验证项 | 结论 | 实测依据 |
|---|---|---|
| MKV stream copy 与关键帧分片 | **PASS** | 5 路各 3 片；前两片均为 `60.000s`，首视频包均为关键帧；ffprobe、全解码和 SHA-256 均通过 |
| 30 秒音频旁路 | **PASS** | 16 kHz、单声道、PCM16；常规片 `29.951～30.016s`，尾片 `0.086～28.076s` 按实际样本数计算 |
| 音频输出阻塞隔离 | **PARTIAL_PASS** | 同一 FFmpeg 多输出在音频 FIFO 阻塞 12 秒时产生 0 个视频片；独立音频旁路阻塞时录像进程持续并产出 `17.933s` 媒体 |
| 5 路并发与后处理隔离 | **PASS（合成范围）** | 5 个 session、15 个 FFmpeg 进程；模拟后处理 SIGSTOP 时 5 路均继续录制 |
| FFmpeg/网络/Supervisor 故障 | **PARTIAL_PASS** | SIGKILL、14 秒断流、孤儿回收、截断文件恢复均通过；真实容器 stop/start 重启未执行 |
| PTS、RecordingRun、RecordingGap | **PASS（POC 范围）** | SIGKILL 后 gap `3.733s`；14.014 秒断流映射为 `14.000s` gap；重启源从最新 HLS 片开始，未观察到重复区间 |
| 浏览器播放与定位 | **PASS** | 派生 H.264/AAC MP4 `121.432s`；HTTP Range 206；Chrome `seek=15.000s`、`readyState=4` |
| 媒体封存至模拟 ASR 可用 | **PASS（模拟范围）** | 29.951 秒 WAV 封存后 `309.54ms` 可用；6.060 秒尾片封存后 `29.78ms` 可用；未调用真实 ASR |

## 2. 测试设计

每个通道使用独立 `testsrc2` 画面、不同颜色边框和不同 sine 频率，由独立 FFmpeg publisher 实时生成 2 秒 HLS 片，时长上限 360 秒。ASCII 文字标签没有采用，因为本机 FFmpeg 9.1 构建不含 `drawtext`；FFmpeg 9.1 的 `testsrc2` 也没有 seed 选项，因此 fixture manifest 明确记录 `seed: null`，并用边框颜色、频率和文件 hash 标识通道。

录像侧使用参数数组启动 FFmpeg，不经过 shell：

- 主路：HLS 输入 → `-c copy` → Matroska segment muxer → 目标 60 秒、`break_non_keyframes=0`。
- 音频旁路：独立 FFmpeg 进程 → 16 kHz/单声道/PCM16 WAV → 目标 30 秒。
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

主测试数据根目录从约 3.95 MB 增长到 207.81 MB；1510 次 loopback HTTP 请求共传输 185,184,284 字节，HTTP 错误响应为 0。网络值是受控 HTTP 服务实际发出的 body 字节，不是宿主网卡计数器。视频和音频旁路各自拉取同一 HLS，因此约等于两倍合成源码率。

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

因此建议保留 ARCH-21 的“独立监督旁路”方向，正式采用独立音频进程，而非同进程多输出。该建议仍需用户确认并进入 ADR。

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
| CAP-04 | PARTIAL | FFmpeg kill、网络断流、Supervisor kill、孤儿与异常文件通过；真实容器 stop/start 未执行 |
| CAP-06 | PASS（本地派生范围） | Range 206、Chrome 播放和 seek 有实际证据 |
| AT-002 | PASS（合成范围） | 5 个独立 session/run/segment 可分别定位；未实现正式 UI |
| AT-003 | PASS（合成范围） | 同一 session 断流续录，新 run 与 14 秒 gap 明确 |

## 10. 必需后续

1. 在正式目标容器内重跑 Supervisor → FFmpeg 进程树、容器 stop/start、只读根/数据卷和资源限制；通过后才能将 CAP-04 和 POC-01 标为 PASS。
2. 用户审核独立音频进程 ADR 草案；未批准前不修改正式 decisions。
3. 将 PTS 真实时长、`live_start_index=-1`、恢复幂等、孤儿进程身份检查列入 M1 回归。
4. 真实平台源协议、编码变化、签名 URL、限频和 72 小时容量仍需后续独立授权 POC，不得沿用本次合成结论冒充已通过。

## 11. 复现与清理

主脚本：

```bash
./scripts/poc01_reproduce.sh /tmp/finintel-poc01-full
```

工程检查：

```bash
./scripts/poc01_code_checks.sh
```

实际结果为 Ruff check/format、mypy strict、pytest 13 项和 unittest 13 项全部通过。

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
- `evidence/contract-regression.txt`、`unit-tests.txt`、`code-checks.txt`、`acceptance-assertions.txt`、`security-scan.txt`、`process-cleanup.txt`：回归、安全与清理检查输出。
- `evidence/MANIFEST.sha256`：除清单自身外的证据文件 SHA-256。
