# M1-02 · 合成录像按片内偏移抽检

2026-12-17。依据 [UI-006](../../design/ui-ux.md)、[CAP-06](../../architecture/capture-media.md)、[ADR-013](../../adr/ADR-013.md) 和 [ADR-054 提案](../../adr/ADR-054.md)。只读检查本地合成 MKV，沿用[可信快照和解码限制](decode.md)。

## 操作

在 backend 目录配置原本地测试库和媒体根目录后运行以下命令。

```bash
.venv/bin/python -m finintel.entrypoints.diagnose_tail "$RUN_ID" --seek-ms 1000
```

该参数与完整解码选项互斥，范围为 0 至 2147483647 的整数毫秒。每个文件独立以首个视频帧的显示时间为零点。FFmpeg 对摘要匹配的快照顺序解码，按显示时间过滤，只允许返回至多一帧的单像素数据作为判据，不落盘。文件被替换时丢弃结果。

- seek_ms 记录请求偏移，不代表实际命中帧的时间。FOUND 表示指定偏移处或之后存在可解码视频帧。NO_FRAME 表示没有这样的帧，包含超过末帧的情况。
- FAILED、TIMEOUT、LIMIT、UNAVAILABLE 分别表示解码失败、超时、超过限制、程序不可用。上述异常和 NO_FRAME 均要求核查。NOT_RUN 表示未执行，须结合文件 status 查看原因。
- 该模式不检查音频。未验证跨分片或断流时间映射、浏览器随机定位、授权派生播放或真实平台，不用于判定正式播放验收通过。

## 验证与回退

在 backend 目录对 src/finintel/recording/diagnostics.py、src/finintel/entrypoints/diagnose_tail.py 和 tests/test_tail_seek.py 执行 `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy`。首次导入顺序检查有误，修正后均退出 0。`.venv/bin/pytest -q tests/test_tail_{decode,diagnostics,seek}.py --tb=short` 退出 0，14 项通过。包含真实 FFmpeg 合成的非零起点、末帧与其后 1 毫秒、超时和摘要不符拒绝。联调见[并行记录](../M1-parallel.md)。无迁移。回退时同步撤下命令选项与诊断字段。
