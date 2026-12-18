# M1-02 · 监管器强制终止与同场续录

2026-12-17。沿用 ARCH-19、[ADR-013](../../adr/ADR-013.md)、[ADR-054 提案](../../adr/ADR-054.md)和[异常对账流程](reconcile.md)。本轮只覆盖 AT-003、AT-012 的部分合成场景。

## 故障注入

[集成测试](../../../backend/tests/integration/test_recording_crash.py)在临时 PG 和测试目录中创建独立场次。测试启动单独的 Python 监管器，运行真实 FFmpeg，输入为本地生成的 50 秒合成 TS。仅替换供流方法，借助 Unix 套接字传递 FFmpeg 标准输入管道写端的副本，控制 EOF 的发生时间。测试进程不接收录制锁描述符。

1. 等待数据库提交第一个五片批次后，通过本测试持有的直接子进程句柄发送 SIGKILL 并等待退出。禁止使用数据库中的 PID 查杀进程。
2. 在临时库将该租约到期时间调至数据库当前时间之前。此时 FFmpeg 仍在等待输入，继承的排他锁阻止接管，对账扫描不能结束旧运行。
3. 关闭写端副本，使 FFmpeg 收到 EOF 自行结束。等待对账确认前缀，旧运行进入 INTERRUPTED，未核验尾片保留。等待句柄、封存、进程退出和恢复的步骤均设有超时。
4. 以合成的同场 LIVE 观测重新确认，按已提交终点加 5 秒作为续录起点，录制 8 秒合成输入。检查监管器 epoch 改变、fence 与运行序号各递增一次、数据库登记完整的 5 秒 DISCONNECT 区间。这个间隔由测试显式给定，不能据此推断真实断流时长。

## 验证与范围

- backend 下对 `tests/integration/test_recording_crash.py` 执行 `.venv/bin/ruff check`、`.venv/bin/ruff format --check` 和 `.venv/bin/mypy` 均退出 0。
- 仓库根目录 `bash scripts/test_m1_pipeline.sh` 首轮退出 0，临时 PG 17.12 共 14 项通过，包括本项强制终止与续录。最终联合复测见[并行记录](../M1-parallel.md)。

仅使用 Unix 文件描述符、单机共享目录和临时库。未演练整机断电、容器重建、跨卷恢复、平台状态探测和尾部 MKV 修复。未新增迁移、服务或生产开关。回退只需撤回测试、测试入口和对应记录。
