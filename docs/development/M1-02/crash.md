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

## 2026-12-18 临时采集容器重启演练

执行 `bash scripts/test_m1_pipeline.sh --container-restart`。使用本机已有 finintel-collector 镜像（可由 FININTEL_IMAGE_TAG 指定标签）和脚本新建的 PG17，容器内只连接共享网络命名空间的回环数据库。只读挂载本次源码与测试目录，使用临时账号、独立容器可写层和合成媒体。无需登录平台或启用采集开关。只对本次 docker create 返回的容器 ID 发送 SIGKILL，退出时释放测试容器和临时库。

1. 在容器中运行真实 RecorderSupervisor 与 FFmpeg，供给 80 秒合成 TS 后保持输入打开。数据库已提交两批次、第一片已关闭且第二片存在时，外部脚本终止整个容器并要求退出码为 137，然后重新启动同一容器。
2. 检查点文件仅保存测试对象标识，恢复位置由数据库及清单决定。重启时旧租约仍有效，禁止提前取得恢复点。等待数据库租约自然到期，复核锁、TS 清单及 MKV 摘要。原运行标记 INTERRUPTED，补登一片，未核验尾片保留在测试目录，未列入回放。
3. 测试入口显式调用对账并模拟同场 LIVE，加入 5 秒缺口后续录 8 秒。要求运行序号和租约代次各递增一次、监管器 epoch 更新、锁文件身份不变、旧票据写入失败。再次对账后回放索引必须恰好为前片、断流、后片。复用 archive_check.check_clip 逐片校验摘要、派生 MP4，并用 FFmpeg 完整解码两轨。

首轮外层 zsh 用了只读变量，退出 1，不作为通过证据。修正后演练退出 0，缺口 [60064, 65064) 毫秒，两个片段均可解码。初版独立快照 `bash scripts/test_m1_pipeline.sh` 退出 0，70 项通过。后端 `PYTHONPATH=src .venv/bin/python -m pytest -q tests/test_archive_check.py tests/test_recording_rolling.py tests/test_recording_supervisor.py` 退出 0，27 项通过。变更 Python 文件 Ruff 和 mypy 通过。

本项只验证原容器重启后在合成场次进行恢复。未运行真实平台、业务常驻进程的自动接管、容器删除重建、跨卷恢复或整机掉电。5 秒为注入的媒体时间，与租约等待时长无关。无数据库迁移，回滚可切回上版验收工具，原始业务数据不变。后续可继续验证损坏尾片与空间压力下的恢复边界。

### b7fb9e3 本机部署复验

从提交归档将后端、测试入口、临时数据库配置和本文档发布到 `data/releases/b7fb9e3/`，复用本机已安装的后端虚拟环境。进入发布目录执行 `bash scripts/test_m1_pipeline.sh --container-restart` 退出 0，原容器重启、租约保护、续录与双片解码通过，缺口仍为 [60064, 65064) 毫秒。独立提交快照运行 `bash scripts/test_m1_pipeline.sh` 退出 0，73 项通过。后端 `PYTHONPATH=src .venv/bin/python -m pytest -q tests/test_archive_check.py tests/test_recording*.py` 退出 0，105 项通过，1 条 Starlette 弃用警告。四个 Python 文件 Ruff 检查、格式检查和 mypy 通过，静态设计检查通过。部署复核时本机 7 个业务服务健康，8080 健康检查返回 200。本次未重启常驻服务，未操作真实录制。

## 2026-12-19 容器删除重建自动接管

执行 `bash scripts/test_m1_pipeline.sh --container-recreate`，退出 0。演练继续使用临时 PG17、已有 Collector 镜像、只读源码挂载和本地合成 TS，但媒体及检查点改放独立临时绑定目录。第一容器提交前片并保持供流后收到 SIGKILL，退出码 137；脚本随后删除整个第一容器，以相同镜像、网络、源挂载和媒体目录创建第二容器。

第二容器仅凭数据库和持久媒体恢复，不持有第一容器的内存票据。旧租约有效期间不能接管；等待其自然到期后，对账保留未核验尾片，登记可信前缀，递增运行序号、fence 并更换监管器 epoch。自动续录 8 秒后再次核对原片与续录片摘要并完成双轨解码，缺口为 60064～112792 毫秒。脚本输出 `PASS: 常态录制合成 FLV 跨容器重建自动接管并解码通过，原尾片保留`。

同一脚本的原有 `bash scripts/test_m1_pipeline.sh --auto-restart` 回归退出 0，缺口为 60064～112718 毫秒，确认新增容器创建逻辑没有破坏原同容器重启路径。Python 测试入口 Ruff、格式检查与 mypy 通过，Shell `bash -n` 和差异检查通过。本项只证明一次性采集容器的删除重建与合成媒体自动接管，不替代生产常驻服务在业务空闲窗口的实际重建、真实平台录制、跨卷恢复或整机掉电验收。无数据库迁移或生产配置变更。
