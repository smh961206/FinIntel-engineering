# 系统设置三项 P0

主责 M1-06，关联 ADR-336 与 M5-01 的数据库备份子项。验收按每个后台实际版本、逐项改值与恢复、独立副本和隔离恢复分开。M4-04 未通过，保留 M5-01 全业务恢复及 M5-05 设备维护原门槛。

## 实施前调研

2026-12-29 在 GitHub 检索 `prometheus in:name org:prometheus`、`pgbackrest in:name org:pgbackrest`，按发布标签阅读实现、失败测试与发布记录。两者本月均有版本，维护判断仅限本次可核对的发布活动。

| 场景 | 参考与比较 | 本地取舍 |
|---|---|---|
| 配置改变或加载失败 | Prometheus [v3.17.0，12 月 11 日](https://github.com/prometheus/prometheus/releases/tag/v3.17.0) 的 [Go 主循环](https://github.com/prometheus/prometheus/blob/v3.17.0/cmd/prometheus/main.go#L1503-L1518) 比较摘要，成功后推进版本，[测试](https://github.com/prometheus/prometheus/blob/v3.17.0/cmd/prometheus/main_test.go#L1264-L1284) 核对失败后旧日志级别和下一次生效。单进程回调无法证明多个消费者加载 | 本机以数据库发布版本代替文件摘要。沿用既有准入与任务冻结，每台后台报告当前版本，失联或部分切换不能报全量成功。逐项变更运行规则后核对使用位置 |
| 副本不完整或存储不可用 | pgBackRest [2.60.2，12 月 21 日](https://github.com/pgbackrest/pgbackrest/releases/tag/release%2F2.60.2) 修复仓库异常后的归档问题。[C 实现](https://github.com/pgbackrest/pgbackrest/blob/release/2.60.2/src/command/backup/backup.c) 完成清单及归档检查后才结束，[测试](https://github.com/pgbackrest/pgbackrest/blob/release/2.60.2/test/src/module/command/backupTest.c#L1736-L1785) 拒绝缺失或无效清单续传 | 物理备份与 WAL 归档需要额外配置和资源。本次复用 PG17 只读逻辑快照、摘要清单和断网临时库比对。未挂载目标时保留真实同盘结论，不向其他设备自动试写 |

仅借鉴设计，独立实现，无上游代码或新增依赖。

## 本机运行和回退

- [配置核对](../../../backend/src/finintel/ai/worker_versions.py)与[消费者](../../../backend/src/finintel/entrypoints/worker.py)按 [ADR-336](../../adr/ADR-336.md) 执行。可读取版本不证明供应商已接受。实时转写与分析的有效限制由业务调用位置直接读取，联调可在只读事务核对同一函数，实际新任务另验。
- 主线运行 `backend/.venv/bin/python -B scripts/settings_backup.py --print-agent` 生成当前用户的 LaunchAgent 配置。安装为 `~/Library/LaunchAgents/local.finintel.settings-backup.plist` 后以当前图形用户域加载。登录并启动 Docker 后每半小时检查，到距上次自动成功满 23 小时的空闲窗口执行，失败后至少 3 小时再试。中途发现保护对象时中止本次操作。不会自动删除历史副本，空间小于等于 20 GiB 时拒绝写入。7 日 4 周为保留目标。卸载只需在该用户域卸载该项并停用其配置。
- 生成时可用 `--destination` 与 `--volume-uuid` 绑定已授权的外置卷私有目录，校验物理卷、权限、空间和逐文件回读摘要。磁盘未指定时只写本机，已指定但失效时不把同盘副本记作异盘成功。归档含业务数据及加密凭证，应使用受保护磁盘，单独保管现有主密钥。本机 `data/finintel-demo/backups` 下新副本包含同一快照的数据库、媒体目录和核对清单。临时数据库断网，无端口，无正式数据目录挂载。按表行数、文档内容及版本、设置、索引、扩展、会话排除情况核对。正式切换仍需另外授权。

## 代码回归

- `backend` 下 `.venv/bin/python -B -m pytest -q --tb=short tests/test_{managed_service_loading,pro_loaded_marker,worker_versions,worker_control,deepseek_pricing,openapi_contract}.py` 共 64 项通过。沙箱内控制套接字被拒绝，改用宿主机的临时套接字。11 个变更的后端文件通过 Ruff 及 mypy。`PYTHONPATH=scripts backend/.venv/bin/python -B -m pytest -q scripts/test_settings_backup.py` 4 项通过，覆盖同盘拒绝、模拟异盘回读及损坏、录制保护。
- `bash scripts/test_m1_pipeline.sh --system-budget` 两组 4 和 3 项通过。密钥迁移用例与服务管理共用库时预期两条登记、实际四条。保持断言，使用相同脚本的独立临时库，后段单独执行 `tests/integration/test_managed_service_runtime.py`，4 和 1 项通过。验证合成凭据、旧任务等待、自动交接请求、重建适配器、版本冻结及旧版准入。未向真实供应商发送请求。
- `apps/web` 下 `pnpm typecheck`、变更页面 ESLint 和 `pnpm exec vitest run --maxWorkers=1 src/pages/settings/{ExternalServicesPage,SystemSections,RuntimePage}.test.tsx` 通过。保留目标文案首次不匹配，澄清为“计划保留”并补充异盘与同盘断言后 31 项通过。上述通过项退出码均为 0。
