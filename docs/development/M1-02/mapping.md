# M1-02 · 合成场次的音视频区间映射

2026-12-17。依据 [CAP-06](../../architecture/capture-media.md)、[UI-006](../../design/ui-ux.md)、[ADR-013](../../adr/ADR-013.md) 和 [ADR-054 提案](../../adr/ADR-054.md)，仅核对离线登记。

## 边界

[map_audio](../../../backend/src/finintel/recording/mapping.py) 在调用方的可重复读快照中接收场次和音频 MediaSegment 主键。限同一合成录制运行，要求完整清单标志和封存终态。核对音频 16 kHz 采样数向上取整的毫秒时长、FFmpeg 视频清单相对首片记录的区间、内容归属和视频媒体登记。以会话毫秒半开区间求交集。录像序号仅用来核查相邻性，禁止按目标片长推算时间。

| status | 含义 |
| --- | --- |
| MAPPED | 有序交集完整覆盖音频分片，列出录像分片及媒体标识、会话交集起止毫秒和相对该片清单起点的 offset_ms |
| GAP | 相交区间存在显式断流，含尚未闭合的缺口 |
| INCOMPLETE | 未完整封存、缺片、边界不接续或尾部不足，哪怕只差一毫秒也不向下舍入 |
| INVALID | 运行、内容、媒体登记、时间证据冲突或区间重叠 |
| UNAVAILABLE | 关联视频已释放或缺少可用的 MKV 文件登记 |

异常结果不含局部切片。映射只表达现有分片登记关系，不读取文件，不承诺音画同步、可解码或可播放。音频文件可用性须独立核查。清单起点与[首帧抽检](seek.md)的零点未证明一致，不可将 offset_ms 直接传给 --seek-ms。未推算缺口、逐字或帧级时间。

## 验证与回退

在 backend 目录，对 src/finintel/recording/mapping.py、tests/test_recording_mapping.py 执行 `.venv/bin/ruff check`、`.venv/bin/ruff format --check` 和 `.venv/bin/mypy`，均退出 0。`.venv/bin/pytest -q tests/test_recording_mapping.py --tb=short` 退出 0，7 项通过，含不等长跨三片、边界、尾差、缺片与异常来源。临时 PG 验证见[并行记录](../M1-parallel.md)。

未新增迁移、对外 API 或写入。回退时同步移除调用方的映射字段和只读模块，保留原始媒体与已登记区间。
