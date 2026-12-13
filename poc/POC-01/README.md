# POC-01 本地合成流录制与恢复

本目录仅用于验证 ARCH-19～22、ARCH-40 和 CAP-03/04/06、AT-002/003 的离线技术门槛，不是正式 Collector、数据库或业务模块实现。

## 安全边界

- 仅生成 `testsrc2 + sine` 合成媒体；宿主脚本使用 loopback，容器门禁使用 Docker `internal` 网络。
- 不访问真实直播平台，不读取真实 Cookie/API Key，不调用 ASR、搜索或其他付费接口。
- 所有 FFmpeg/FFprobe 调用均使用参数数组，不使用 shell 字符串拼接。
- 不使用 `shell=True`，不关闭 TLS 校验，不复制尚未通过复用审查的上游代码。
- 浏览器只加载本机回放页面；Host 解析规则将非 loopback 域名映射到本地。

## 执行

```bash
./scripts/poc01_reproduce.sh /tmp/finintel-poc01-20261213
./scripts/poc01_container_gate.sh /tmp/finintel-poc01-container-20261213
```

默认并发录制 145 秒，随后执行音频阻塞、模拟 ASR 可用延迟、FFmpeg SIGKILL、HTTP 断流、Supervisor SIGKILL/孤儿回收、截断 MKV 恢复和 Chrome 播放/seek。完整运行通常需要约 5～8 分钟。

执行器会：

1. 启动 5 个独立本地 HLS 合成源。
2. 为每路启动独立录像 FFmpeg 和音频旁路 FFmpeg。
3. 录制 stream copy MKV，目标 60 秒并在实际关键帧边界切分。
4. 生成 16 kHz、单声道、PCM16 WAV，目标 30 秒并验证尾片。
5. 每 2 秒采集 FFmpeg CPU/RSS、磁盘写入和 loopback HTTP 字节计数。
6. 注入故障并将状态写入 SQLite、ffprobe JSON、资源 JSONL、HTTP 请求日志和 raw summary。
7. 派生 H.264/AAC MP4，用本机 Google Chrome 无头模式加载并 seek。
8. 校验 WAV 封存到模拟 ASR task spool 的本地可用延迟，不调用真实 Provider。

容器门禁额外执行真实 `docker stop/start`、SIGKILL、源流暂停、只读根、持久卷、manifest 重建和音频 worker 阻塞/kill/积压。最终候选只有一个 FFmpeg 连接上游，另以本地 6 秒 TS spool 为音频 worker 提供输入。

## 代码结构

- `finintel_poc01/source_farm.py`：合成源、fixture 清单、阻塞 FIFO/TCP sink。
- `finintel_poc01/supervisor.py`：独立进程组、watchdog、重启、进程身份检查和孤儿回收。
- `finintel_poc01/state.py`：POC SQLite 状态，验证 RecordingRun、segment、gap 和进程记录。
- `finintel_poc01/validation.py`：ffprobe、关键帧、哈希、解码检查、MKV 恢复和 PTS/session 映射。
- `finintel_poc01/metrics.py`：CPU、RSS、磁盘和 loopback 网络采样。
- `finintel_poc01/playback.py`：兼容 MP4 派生、Range 206 和 Chrome seek 结果回传。
- `finintel_poc01/runner.py`：可重复执行的完整场景编排。
- `finintel_poc01/container_source.py`、`container_collector.py`：独立 source/collector 容器进程。
- `finintel_poc01/spool_audio.py`：单上游本地 spool 的独立音频 worker。
- `finintel_poc01/container_gate.py`：容器恢复、源中断和音频故障矩阵。
- `finintel_poc01/manifest.py`：持久 manifest 原子写入与 DB/磁盘对账。
- `tests/`：命令数组、Range、状态、manifest、音频 spool、门禁判定和统计函数单元测试。

SQLite 只是验证领域不变量的 POC 存储，不代表正式 PG17 schema；正式实现仍须由 Alembic 管理。
运行时没有第三方 Python 依赖；Ruff、mypy、pytest 仅作为固定版本的开发工具写入 `uv.lock`。

## 单元测试

```bash
./scripts/poc01_code_checks.sh
```

## 状态解释

只有 `raw/summary.json` 与报告记录的实际运行证据可以决定通过状态。静态代码、mock 或桌面播放器结果不能替代 Chrome、ffprobe、进程和文件证据。
