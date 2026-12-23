# M1-06 · 多 Worker Pro 已加载标记修复验收

## 问题与变更

ADR-262。主 Worker 启用 Pro 并写入 `external_services.runtime.deepseek.pro.loaded=2` 后，仅处理 `batch_analysis` 且未启用 Pro 的批处理 Worker 启动时调用共享凭据加载逻辑，把同一全局键清空。管理中心因此可能在主 Worker 实际已加载 Pro 时显示“未加载”。

`mark_shared_loaded` 的 `pro_loaded` 改为三态：`True` 保留 Pro 状态，`False` 才清除，`None` 不修改。Worker 入口计算责任：构造 Pro 适配器时传 `True`；没有 Pro 时，仅未限制队列的全量 Worker 或队列包含 `realtime_analysis` 的主路由传 `False`；仅批处理或其它专用队列传 `None`。凭据已加载版本仍由各 Worker 正常写入，调用准入不共享 Pro 能力。

## 验证

- `backend/tests/test_pro_loaded_marker.py` 覆盖 Pro 已加载、全量或主路由禁用、批处理与其它专用队列保留，以及共享凭据函数三种写入状态。专项 8 项通过。
- 相邻的价目、适配器与缓存测试合计 28 项通过；Ruff、格式和 mypy 通过。
- 临时 PG17 的 `test_managed_service_runtime.py::test_managed_runtime_migration` 通过 1 项，确认真实数据库上的运行配置发布、读取和回退未回归。
- 2026-12-24 02:48～02:50（北京时间）发布 `data/releases/pro-marker-7a8fb9e5-20261224`。每次仅重建目标 Worker，门禁均为 `PROTECTED=0 EXEMPT=0`，未使用申明辉豁免。主 Worker `76c97867b601`、批处理 1 `4f20aea1982d`、批处理 2 `ae597669da3e` 均健康且重启 0；API、Web、Collector、Scheduler、auth-egress、DB 实例未变。
- 按原故障顺序复验：主 Worker 启动后 Pro 标记为 V2；随后再次重建并等待批处理 Worker 1 健康，标记仍为 V2。Flash 标记也保持 V2。部署详情见该发布目录的 `deployed.json`。

## 回滚

无数据库迁移，不改价目、账本、任务或凭据。回滚代码前须重查录制门禁，仅恢复三个 Worker；历史标记按实际已加载版本保留。
