# 2026-12-26 现行文档校对与归档

代码基线 `ecfde204`。按工作区源码和测试复核现行说明。未调整产品范围、服务、部署、计费、数据库或业务任务状态。

| 涉及任务 | 核对结论与入口 |
|---|---|
| M1-01、02 | [按账号监控](../../backend/src/finintel/collection/live_poll.py)和录制。常态 5 秒，旧 30 秒对照独立。抖音已核验房间优先 enter，保留 UID、reflow 与授权回退。补入 [FLOW-17](../development/poc-matrix.md) |
| M1-03、04、07、08 | [直播阅读与任务](../design/web-current.md)区分转写、校对、语义分段、主题和总结。单阶段重算有后端接口，Web 无通用重算表单。分离现行 UI、规划和历史记录 |
| M1-05、06、09、M3-01 | 删除录播后的文件清理不代表冗余媒体回收已验。服务登记、发布、进程加载与实扣分别验。巡检区分已读与解除，直接发布 PT-026 V4 未证明模型质量 |
| M2～M5、移动端 | 保留音画、作品、研究、发布及移动端的[计划与前置](../development/roadmap.md)。[路由占位文案](../../apps/web/src/appRouter.tsx)中内容中心、知识库、观点追踪、报告中心仍含旧里程碑。以实际占位状态和任务图为准，本次未改页面 |

## 精简范围

按 [归档说明](README.md) 拆出 32 个任务和 1 份跨模块明细，保留证据路径、原始清单和全部任务状态。合并归档与主表对比整理前的 YAML，原字段和证据均保留。更新了关联决策、M1-02 的历史观测说明和 M1-09、M3-01 的待验范围。需要回退时一起恢复主表、历史目录、文档引用和检查入口，合并整理后新增的证据。

按字节合计，START-HERE、架构决策、backlog 和 progress 从约 1.37 MB 降到约 159 KB。此值仅表示文件体积。日常可用[任务查询](../../scripts/task_context.py)只读一项。历史证据不会被清理命令或版本控制自动删除。

## 离线验证

下列命令在仓库根目录或对应的安全快照执行。Python 使用 backend 虚拟环境。除单列未通过项外，所列命令退出 0。

- `sh scripts/ci_contracts.sh`、`python scripts/validate_openapi_official.py`、`python scripts/validate_m2_preimplementation.py`。61 项任务、198 个验收编号、306 条 ADR，包含 84 个 ARCH 和归档索引。首次快照发现 POC-07 链接及绑定决策引用问题，修正后复核。OpenAPI 校验覆盖 153 条路径，未将规划接口计为可调用。
- 在 backend 运行 `.venv/bin/python -B -m pytest -q --tb=short -p no:cacheprovider tests/test_{web_current,openapi_contract,notice_contract,douyin_offline,douyin_discovery_retries,summary_profiles,task_stages}.py`，52 项通过。用相同参数运行 `../scripts/test_{task_context,runtime_baseline,runtime_watch}.py`，48 项通过。新增两个脚本通过 Ruff 检查、格式和 mypy。
- `pnpm --dir apps/web docs:check` 4 项，`pnpm --dir apps/web exec vitest run --maxWorkers=1 PageHeader` 23 项。`pnpm --dir apps/web api:check`、`git diff --check` 通过。
- `python scripts/poc03_closeout_audit.py` 在原工作区核验 5 个验收项、195 个证据条目及 13 份最终清单，退出 0。仅含 Git 文件与本轮新增文件的隔离快照退出 1。清单依赖本机被忽略的 32 个日志，16 个非空。未改清单、放宽校验或将原始日志纳入 Git。

没有运行完整 make check、浏览器业务验收、数据库迁移、真实平台、付费模型或部署。未执行录制门禁，也未使用豁免。下一步可继续 M1-02 的离线回归和现有页面交互评审。
