# M1-02 · 合成录像只读解码检查

2026-12-17。沿用 [ADR-013](../../adr/ADR-013.md)、[录制契约](../../architecture/capture-media.md)和[尾片只读检查](diagnostics.md)。补充 AT-003、AT-012 和 UI-006 的离线证据。未验收播放、定位及线上可用性。

## 使用和判读

[诊断接口](../../../backend/src/finintel/recording/diagnostics.py)默认只核对文件和摘要。显式传入 `decode=True` 才检测 MKV 音视频解码。在 backend 目录沿用原本地连接和媒体根目录设置，运行以下命令。

```bash
.venv/bin/python -m finintel.entrypoints.diagnose_tail "$RUN_ID" --decode
```

每项 `status` 保留原含义。新增 `decode` 单独记录解码结果。只有已通过可信摘要检查的 MKV 可进入解码。若文件在解码期间被替换或修改，返回 PENDING，丢弃本次解码结论。

| decode | 含义 |
| --- | --- |
| NOT_RUN | 未启用、非录像项或不满足检查条件 |
| DECODED | FFmpeg 已成功处理首路视频和首路音频，两路均有输出 |
| FAILED | FFmpeg 返回失败，包括格式不符、缺少预期音视频流或解码错误 |
| UNAVAILABLE | 本机无法启动 FFmpeg |
| TIMEOUT、LIMIT | 单片执行超时，或片长字节数、剩余运行预算不满足要求 |

解码仅使用内存中已核对摘要的同一份输入，管道传入强制 Matroska 解复用器，协议白名单仅允许 pipe。子进程不继承连接配置和 FFREPORT。输出送至空设备，不写文件。每片解码输入上限 64 MiB，单进程超时 15 秒，按运行总预算 60 秒决定是否开始下一片及分配超时。磁盘读取和系统调度可能延长实际耗时。取消后停止后续片，等当前子进程完成或超时并回收。默认只核对摘要的流程仍沿用原限额。

DECODED 只表明此次解码执行成功，不能证明原始时长完整、音画同步、PTS 连续、浏览器兼容或有权补登。未改变租约、数据库、保留期限和正式工作流。

## 验证与回退

在 backend 目录对 `src/finintel/recording/diagnostics.py` 与 `tests/test_tail_decode.py` 运行 `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy`，均退出 0。`.venv/bin/pytest -q tests/test_tail_decode.py tests/test_tail_diagnostics.py --tb=short` 退出 0，8 项通过。含真实 FFmpeg 合成音视频解码、摘要匹配但格式错误、超时、替换文件、拒绝未核验输入及模拟缺少可执行程序。统一联调见[并行记录](../M1-parallel.md)。

回退时禁用命令选项并同步回退诊断字段与调用方，无迁移。未做大文件压力测试、真实平台和断电测试。
