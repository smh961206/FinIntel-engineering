# M1-03～04 · 已关联实体的局部时间轴修订

2026-12-17。沿用[合成实体交接](entity.md)、[ADR-054 提案](../../adr/ADR-054.md) 和 [PRD](../../product/PRD.md)。仅覆盖 FLOW-04、FLOW-05 的离线交接，未接入真实供应商。

## 输入和边界

[联调](../../../backend/tests/integration/test_entity_revision.py)从两份合成 WAV 与 Fake ASR 任务开始。首段校对后生成包含两个主题的时间轴基线。向现有维护循环注入已知实体样本，领取并执行实体关联任务。目录项写入关联后，检查修订窗口只包含第一个主题。旧实体摘要的样本不可投递。随后显式冻结更新样本，维护循环扫描后由 Worker 执行 PT-003 回放，核对版本父子关系、实体摘要、第二个主题的键和摘要未变，以及重复扫描不再投递。

[候选扫描](../../../backend/src/finintel/timeline/trigger.py)、[生成准备](../../../backend/src/finintel/timeline/generation.py)和[发布](../../../backend/src/finintel/timeline/persistence.py)共用会话归属检查，排除已归档或已归并的直播。发布在同一事务锁定内容和场次，再核对录制代次和输入。无匹配样本时不创建自动修订任务。尚未验证真实模型质量及长期积压。

## 验证与回退

在 backend 目录针对上述四个 Python 文件执行 `.venv/bin/ruff format --check`、`.venv/bin/ruff check`、`.venv/bin/mypy`，修复查询返回类型和变量引用后均退出 0。临时 PG17 测试命令和结果见[并行记录](../M1-parallel.md)。

无迁移或公开 API 变更。回退前停用样本注入并核对在途修订任务，保留历史版本和实体关联。
