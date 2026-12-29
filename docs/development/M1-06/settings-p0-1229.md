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

## 2026-12-29 合并、发布与验收

- 配置和数据库备份子项 `59492ed4` 合入 `6e840a76`，保留并行播放器后的本机合并版本 `9384399e`。按线上原包叠加处理进程的消费者入口、版本回报、转写和分析上限。API 保留线上原有的质量批次差异，未带入另一项功能。无数据库迁移。回退使用 `data/releases/settings-p0-9384399e` 下逐服务的原挂载及摘要，继续执行发布锁、录制保护和逐台排空。
- 持锁逐台通过 `scripts/worker_rollout.py` 的预检、排空、积压、费用和接单确认。主处理进程 `576d475bf079`，两台批处理 `2f3414efd5e2`、`7678ebf627a0`，三台期初无归属费用均为零。API `35dbd7d7aec2`，Web `b621caa50930`，独立切换使用 `--no-deps`。各服务切换前后 `scripts/check_live_recovery.py --service` 均无受保护对象，其他八个实例逐项一致。全程保留录制器 `4757334966c0`、启动时间 22:51:24、挂载和重启次数 0。未操作录制、抖音验证或新增付费调用。
- 本机 LaunchAgent `local.finintel.settings-backup` 首次运行中途服务从调度域消失，首份目录缺少最终清单，保留现场，不计成功。重新加载后自动任务退出 0。`daily-db-20261229-154245-v4z4hglm` 归档 127,766,236 字节，隔离恢复核对 89 张表、203 个索引，已登记且登录页面可见。同盘，不含音视频。无已授权外置卷，异盘仅验证拒绝路径与合成文件，未完成异盘实测。次日自动执行、完整业务恢复和真实切换未验。
- 抽屉修复 `a31faa58` 已合入推送，Web 对应 `data/releases/settings-drawer-a31faa58`，52 份本次静态资源和 17 个入口核对成功。密钥与参数编辑器拦截了外部点击，且关闭时提前移除内容。两条新增用例修改前均失败。改为由现有 Radix 对话框处理蒙层和退场生命周期，保留提交保护、非敏感草稿与焦点恢复。窄屏密钥、参数、计价明细保留可点蒙层。居中授权验证弹窗保持独立约束。`pnpm exec vitest run --maxWorkers=1 src/pages/settings` 6 文件 85 项、变更页面 ESLint、`pnpm api:check` 和 `pnpm build` 均退出 0。构建保留既有大包提醒。
- 北京时间 23:48 至 23:49，临时 Chrome 无交互登录本机，1440 与 390 像素视口依次完成八区 16 项。补测三家财经密钥和计价明细，两轮共 16 次关闭。14 次蒙层、Esc 和关闭按钮各一次，逐次检查蒙层淡出、右侧抽屉动画开始和结束、面板消失及触发按钮还焦。两轮浏览器验收退出 0，未发生请求错误，未保留密码或会话。窄屏为浏览器视口。
- 版本实测为共享凭据 V1、ASR V1、Flash V2 各 3/3 台，Pro V2 为 1/1 台。本次未更换真实密钥、价格或发起供应商调用。重建后的首笔新调用及真实换钥仍待验。

| 运行项 | 正式页面保存并恢复 | 验收证据与待验 |
|---|---|---|
| 离线开播检测 | 5 → 6 → 5 秒 | 真实离线游标出现 6 秒间隔，恢复后不再有 6 秒游标且已观测到 5 秒 |
| 每场实时转写 | 4 → 3 → 4 段 | 正式 Worker 容器通过只读事务调用接单路径的 `realtime_session_limit`，确认 3 和恢复后的 4。待新直播达到并发边界 |
| 新分析任务重试 | 3 → 2 → 3 次 | 同一方式执行 `analysis_attempt_limit`，含首次在内的尝试上限为 4 → 3 → 4。待新任务冻结和真实失败重试 |

改值与恢复逐次核对保护状态及发布版本。最终 V6，所有值回到原值，保留六笔审计。后续仅按授权和自然样本补验，不主动制造失败或覆盖生产库。
