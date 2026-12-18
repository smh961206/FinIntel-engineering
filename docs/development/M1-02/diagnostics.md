# M1-02 · 异常录像只读诊断

2026-12-17。沿用 [ADR-013](../../adr/ADR-013.md)、[ADR-054 提案](../../adr/ADR-054.md) 和 [录像补登规则](tail.md)。关联 AT-003、AT-012、UI-006 的局部诊断场景，未完成正式验收。

## 范围

[诊断接口](../../../backend/src/finintel/recording/diagnostics.py) `await diagnose_tail(database, root, run_id)` 仅接受已登记的合成运行。以只读事务获取运行和租约快照，释放连接后在线程中读取文件。未结束且租约仍有效时跳过磁盘检查。全程不取得录制锁、不执行外部命令、不改写或删除媒体、不登记补录、不推断时间范围。观察结果可能随运行状态变化，不能替代持锁复核。

按目录描述符逐级打开真实媒体根目录和运行目录，拒绝父目录回跳与软链接。只检查规范 MKV、最终清单，其他任意文件名不输出。读取前检查普通文件和硬链接数，按打开前后的设备、文件编号和变更时间检测替换。目录最多枚举 4096 项，最终清单上限 4 MiB，单个录像上限 512 MiB。工作量和磁盘占用仍应由宿主控制。

## 本地只读命令

在 backend 目录使用已配置临时数据库的环境运行。命令从 FININTEL_DATABASE_URL 读取连接设置，从 FININTEL_MEDIA_DIR 读取受控媒体根目录，默认 /data/media。使用无符号链接的绝对路径，禁止将凭证放入参数。

```bash
.venv/bin/python -m finintel.entrypoints.diagnose_tail "$RUN_ID"
```

[命令入口](../../../backend/src/finintel/entrypoints/diagnose_tail.py)按录制运行 UUID 查询，标准输出为 JSON。退出 0 表示正常封存且全部匹配，退出 1 表示需要复核。退出 2 表示参数、配置、运行归属或查询错误。该命令不修改录制状态或文件。

## 判读

返回录制状态和逐项结果，`run` 表示整个运行。只接受数据库记录的滚动录像摘要，或与数据库摘要、场次、运行、代次和滚动前缀匹配的完整清单。没有摘要时不读取录像内容。

| 状态 | 含义 |
| --- | --- |
| MATCH | 已检查的大小和字节摘要一致，解码另见[可选检查](decode.md)，未核验 TS 和 PTS |
| PENDING | 运行中、未确认尾片或文件在检查中发生变化 |
| NO_DIGEST | 没有可信摘要，不能认定完整或损坏 |
| MISSING | 运行目录或有记录的文件不存在 |
| CORRUPT | 长度、摘要或清单结构与归属不一致 |
| UNSAFE、UNREADABLE | 非普通文件、链接、权限问题或打开失败 |
| LIMIT | 超出读取限额，未做完整诊断 |

仅运行已正常封存且所检查项目全部 MATCH 时 `needs_review` 为假。禁止依据此值自动接管、删除或补登文件。

## 验证与回退

在 backend 目录对 src/finintel/recording/diagnostics.py、tests/test_tail_diagnostics.py、tests/integration/test_recording_diagnostics.py 执行 `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy`，均退出 0。单测 `.venv/bin/pytest -q tests/test_tail_diagnostics.py --tb=short` 涵盖缺失、同长度篡改、缺摘要、归属冲突、名称脱敏、软硬链接和 FIFO，3 项通过，退出 0。临时 PG 的租约检查与统一结果见[并行记录](../M1-parallel.md)。未验证平台媒体、真实断电、挂载替换和跨主机环境。回退时撤下调用入口及诊断模块，无新增迁移和文件写入。

## 2026-12-18 逐片复核建议

只读命令 `python -m finintel.entrypoints.diagnose_tail "$RUN_ID" --decode` 的 JSON 增加 `review_actions`，按规范文件名或 `run` 输出中文建议。空对象表示所选检查未发现待复核项。仍只接受已登记的合成运行。

- CORRUPT 保留原件，对照可信清单与备份。NO_DIGEST 查找已提交的摘要，不从尾片推算时长。两者都不送入 FFmpeg。
- 缺失、链接异常、不可读、待封存、资源超限、解码失败和目标帧不存在分别提示。中断状态即使每片摘要一致也保留运行级提示。
- 退出码 0 表示所选检查无异常，1 为需要复核，2 为配置或参数错误。不自动修复、补登、清理或改变运行状态。详见[低空间演练](rolling.md)。
