# ADR-135 双平台时间戳修整、原始采集进度与归档覆盖复验

2026-12-20，任务 M1-02。基于 [抖音失败长场](douyin-long-live-20261220-1315.md) 和 [B 站成功长场](bili-long-live-20261220-1334.md)，参考 DouyinLiveRecorder 固定参考实现 `main.py` 的容错 FFmpeg、持续取流、stream copy 及重连逻辑。实际 B 站长场输入无重复时间戳且已全量核验；抖音异常源存在重复 PTS/DTS，派生核验拒绝但原始音视频包仍全量落盘。两平台继续使用相同录制入口及按协议共享的实现。

## 变更

- `flv_timeline.py` 跨磁盘块解析 FLV 标签，仅修整派生输入中的 AVC DTS/PTS，编码负载和原 FLV 不变；正常源的输出与输入逐字节一致；重合时间戳最小调整，有界拒绝异常大幅倒序。`flv_continuity.py` 兼容 24 位 FLV 时间戳扩展字段。
- `continuous_processor.py`、`input_recovery.py` 在在线派生、在线重放及闭合输入恢复使用同一确定性修整。原始分卷与已提交录像保持不可变。
- `input_journal.py` 独立观察已写入 FLV 的真实时间跨度，解析失败不影响原件保存；`live_read.py`、`SessionInfo.tsx` 在媒体待核验期间显示原始媒体跨度估算、可信时长和说明，未核验时不扩展播放器资源。
- `archive_check.py` 检测登记范围明显小于原始输入跨度，并拒绝旧版仅恢复首段却有未核验原始输入的情况。已有原始完整输入缺少可用证据时保留实际失败。

## 测试

| 实际命令与范围 | 结果 |
| --- | --- |
| `pytest -q -m 'not integration' --deselect=tests/test_bili_trial.py::test_bili_auto_serial_connections` | 894 通过，64.12 秒，退出 0。另以受控 Unix 套接字运行单项 1 通过，0.54 秒。 |
| `bash scripts/test_m1_pipeline.sh` | 本机随机端口临时 PG17 159 通过，156.81 秒，退出 0。覆盖双平台连续输入、原始分卷和回放，及 125s 原始跨度估算、仅 60s 已核验的视图。 |
| `pytest -q tests/test_archive_check.py` | 最终前缀核验条件微调后 31 通过，0.60 秒，退出 0。初次定向测试 104 通过、1 项旧测试按完整心跳字典匹配而超时，更新断言核对新增原始跨度字段后纳入上述完整非集成通过。 |
| `pnpm test --maxWorkers=1` | 20 文件、287 项通过，53.17 秒，退出 0。TypeScript、相关 ESLint、Vite 独立构建通过。 |
| Ruff、mypy | 相关源文件和测试检查通过。 |
| 候选 Collector 只读挂载合成故障 FLV 及实际 B 站源分卷，`--network none` | 实际 FFmpeg 6.1.1，合成 4 处重复时间戳修整后 11 片 TS、2 片 MKV、66110ms，在线 EOF 前发布、逐包哈希和顺序一致、MP4 双轨解码均通过；B 站真实 412200788 字节 FLV 逻辑输入原样透传、修整 0、跨度 641774ms。 |

## 发布

标准镜像尝试以 `--network none` 构建，apt 缓存未命中且离线无法取得包，出于可复现与依赖稳定改用上次已验收的 `finintel-collector:adr133-continuity` 和专用 `finintel-playback-api:adr133-continuity` 为离线候选基线，仅追加 `timeline135` 隔离源码快照层。两目标候选均构建退出 0，保留原依赖及 FFmpeg/FFprobe。最终工作区 7 个后端源摘要与两容器一致。候选媒体验证如上；标准冷构建未重新验收。

实际 Compose 差异只含目标镜像和 `/app/src` 绑定。Collector `fb5f18f66b97`、回放 API `724b88a07ae4`、Web 入口摘要 `9abbb940b0b3f45ceef55ca75372c1d527d17e80dc35af29e9f49057d1ebacbb`。三个实际保护门禁均为 `[]`，未使用任何豁免；七服务健康、其他目标未重启、无数据库迁移。14:01:12 抖音已启用、OFFLINE、错误 0，下一轮 14:01:17；B 站按本地单平台业务选择关闭。新版 Chrome 实际历史 B 站播放 576.835 秒为 1080×1920、`readyState=4`，顶部已结束、00:10:41。

新部署 API 再次实际执行 `python -m finintel.recording.archive_check 67e0d18f-6ebf-44ab-9c05-c72156f04a8d`，退出 0，输出 `封存验收通过 1 次 11 片 641800 ms`、已登记断流续录区间为空。

上一场抖音原件在实播期间已由本地删除，不能重新处理该原件；本轮以之前保存的逐包审计证据、可复现合成故障和真实 B 站保持不变作为回归。修复后的真实新直播、首尾覆盖、现场失新恢复与五路 72 小时保留验收。M1-02 整体仍 in_progress，M1-05 依赖门槛保留。
