# 12 月 28 日时间轴扩窗恢复与进度核验

主责 M1-07，关联 M1-04、M1-08、M1-09。沿用 [ADR-316](../adr/ADR-316.md)。范围为 AT-004、AT-005、UI-029、UI-037、FLOW-15 中的恢复判定与只读追溯。

## 现场和处理

李大霄抖音 12:29 场的时间轴任务 `fa0a0b22` 分析失败。随后 `6b7cd397` 在同一基线上完成 34 段，前 32 段与原窗口逐个一致，原 65 个版本均在后续 69 个输入版本中。发布版本 `ebf5320d` 的 130 个引用包含既有时间轴。两次输入摘要不同，旧记录无相同窗口标识或显式来源，旧判断漏认恢复。总结两次异常已有恢复凭据，保留本地摘录和汇编说明。

- 后端沿用候选任务配对、对账和交付查询，补查最后失败尝试、成功运行、非模拟时间轴、实际原文引用与版本关系。任务中心、列表、详情、进度和工作流共用证据。只读投影不回写已结束的工作流。
- 直播页的「已恢复」与「待处理」互斥计数，各自进入对应的任务集合。旧历史链接仍可查询全部失败。保留待对账、重试、材料质量与来源。站内巡检的在途和费用规则不变，未创建或清除历史通知。
- 只读对照 39 条时间轴历史失败，原有 13 条可核实恢复，新增两条为 12 月 22 日 `2cdcc96c` 和 28 日 `fa0a0b22`。其余 24 条缺少足够恢复依据，不按场次批量解除。未重跑模型、改写报告或更改费用。

## 发布前验证

下列检查退出码均为 0。首次测试发现旧断言要求重复链接、初版额外关联两次任务表，已调整链接断言并合并候选查询。合成浏览器样本补齐同场正式报告后复验，保留报告不可读时的待核对状态。

- backend 下执行 `.venv/bin/python -m pytest -q tests/test_{task*,live_health,live_delivery_scope,summary_delivery}.py --tb=short`，169 项通过。改动的四个 Python 文件通过 Ruff 和 mypy。
- 主线录制保护检查无受保护对象。沿用 `scripts/test_m1_pipeline.sh` 的隔离建库流程，单独限额临时 PG17 内执行 `python -m pytest -m integration -q --tb=short -x tests/integration/{test_task_delivery_pg,test_live_delivery_progress,test_notice_pipeline,test_live_progress_reuse_pg}.py`，11 项通过。覆盖双平台、错序、缺引用、异场、异基线、异输入、待对账、跨工作流及按场次筛选。
- apps/web 下执行 `pnpm exec vitest run src/pages/{LivePage.test.tsx,taskFilters.test.tsx,live/LiveProcessing.partial.test.tsx,TasksPage.test.tsx} --maxWorkers=2`，219 项通过。改动文件 ESLint、Prettier 通过，`pnpm build`、`pnpm docs:sync` 和 `pnpm docs:check` 通过，清单无差异。Chrome 沙箱内使用合成数据实测抖音与 B 站、390 和 1360 像素、已恢复及失败共八组，核对红点、次数、来源、宽度及键盘跳转。
- 不涉及迁移、配置、模型和调度变更。回退先切回 Web，API 及各消费者按原快照分别复查门禁与排空。保留费用、检查点和原始证据。真实双平台长场、登录后多标签通知和模型质量仍待独立验收。

## 合入与本机上线

2026-12-28 14:50，主线 `38817543` 已合入并完成本机选择性部署。合入时保留 `bc642f4d` 的阅读范围。合并树再次运行设计校验、8 项 Web 现行文档检查、219 项页面测试和 Web 构建，退出码均为 0。构建仍提示已有大分包。

- 在用后端按 `348058c2` 的实际 308 个文件复核，仅替换 `runtime/task_delivery.py` 和 `runtime/task_filters.py`。候选摘要 `f1e157febc06`，回退摘要 `fc997c4a48ab`。实际候选用 `pytest -q backend/tests/test_{task_delivery,live_delivery_scope,task_center_search,live_health}.py` 验证 51 项通过。Web 在用基线 `f0c9fa27` 与本轮隔离树之间只有本轮改动影响产品构建，保留旧版 JS 和 CSS。未一并发布独立的 PT-010 校验优化或 M1-11 阅读变更。
- 本机 `data/releases/m107-topics-38817543/` 保留计划、配置链、源码、资源清单及回退引用。按主线 `scripts/check_live_recovery.py --service` 在锁内逐服务复查，均无受保护对象。API、Web、batch-worker-1、batch-worker-2、worker 依次独立切换，使用 `--no-deps --no-build --pull never`。每台消费者分别通过 `scripts/worker_rollout.py` 的预检、排空、在途费用、断点与积压复核，三份积压基线各 0 项，全部恢复接单。9 个常驻实例健康，585 个 Web 文件与清单吻合。录制器 `ef52d05d6068`、启动时间、挂载和重启次数 0 均不变。调度、数据库与出口未切换，无本轮服务待部署。
- API 容器内使用强制只读事务复核李大霄抖音 12:29 场，五个阶段均为 SUCCESS。时间轴、总结的已恢复筛选分别命中 1、2 项，待处理和待对账均为 0。原任务 `fa0a0b22`、`3281017a`、`a04f8884` 均保留失败记录。当前时间轴引用 665/665 个非空原文锚点。已发布总结仍为 READY，可读、非模拟，39 个小节、665 条引用、6 个材料缺口，保留本地摘录及汇编说明。详见[原始交付](M1-07-gap-20261228.md)。
- 本机已部署静态资源经 Chrome 合成 API 再验八组通过，未使用用户登录会话。未重新触发业务调用或扣费，未改写旧报告。后续可离线抽查其余历史失败的缺失证据，不能推断其均可恢复。
