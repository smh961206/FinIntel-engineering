# POC-01 容器恢复证据

本目录记录 linux/arm64 独立 Collector 容器的实际恢复门禁。

- `container-gate-summary.json`：最终机器汇总，`passed=true`。
- `main-validation.json`：主 session 的 run、segment、gap、manifest、哈希、ffprobe、解码、音频 task 与最终进程断言。
- `container-trace.jsonl`、`container-trace-audio-strong.jsonl`：正常 stop/start、SIGKILL、源暂停及增强音频故障时间线。
- `container-image.json`：镜像 digest、Python/FFmpeg 版本和 UID。
- `manifest.json`：主 session 持久 manifest 快照。
- `container-segment-table.csv`、`container-gaps.csv`：真实容器录制映射。
- `container-audio-tasks.jsonl`、`container-audio-latency.json`：单上游 6 秒 spool 产生的模拟 ASR task 与延迟。
- `container-process-records.json`：最终 ACTIVE=0；旧异常 namespace 记录保留为审计状态。
- `validation.txt`：命令、故障窗口和测试器修正记录。
- `ffprobe/`：复制到宿主的容器媒体 ffprobe JSON。

完整容器恢复阶段曾因最终汇总表达式遍历错误在全部阶段打印 PASS 后返回 1。该表达式已修复，并用同一 `gate_passed()` 对已生成证据重新评估为 true；没有重跑或替换任何媒体故障结果。
