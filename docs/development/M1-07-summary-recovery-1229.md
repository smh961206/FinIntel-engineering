# M1-07 整场总结和章节阅读恢复

2026-12-29。主责 M1-07，关联 M1-04、M1-11，验收 AT-005、UI-038、UI-042。先独立修复 Web 并在本机查看 27 日、29 日午场，再实现整场工作流与离线验证。产品侧新增付费限额 0 元，不做 A/B，不创建或发布提示词，不触发历史重算。开发侧可用额度不可见。

## 复现与前置对比

当前报告 V2 的 27 日 42 节和 29 日 32 节均无标准专题标签。旧展示把非空第一章当成整场导语，普通章节被跳过。用已发布报告在内存调用实际阅读函数，两场除导语外可读章节均为 0。29 日标题由章节词组拼出。重复现象涉及阅读、搜索、复制及依赖同一可读判定的入口。仅修正文展示，原始引用、摘录和任务版本保留。

2026-12-29 在 GitHub 按 fallback、pending_writes、ModelRetry 搜索，核对公开发布记录和固定提交。以下仅对比，不拷贝代码、不引入依赖。

|项目与版本记录|源码和测试|适用边界及选择|
|---|---|---|
|[react-markdown 10.1.0](https://github.com/remarkjs/react-markdown/releases)|[过滤保留子节点](https://github.com/remarkjs/react-markdown/blob/f9ca66ec73d218127bff56b41a583bba1fb96125/lib/index.js#L396-L414) 与 [测试](https://github.com/remarkjs/react-markdown/blob/f9ca66ec73d218127bff56b41a583bba1fb96125/test.jsx#L477-L491)|展示层分开判断容器和正文。沿用本地 React 结构化块，无需 Markdown 解析器。仅对通过原文和出处检查的章节恢复正文。|
|[LangGraph 1.3.6](https://github.com/langchain-ai/langgraph/releases)|[按任务定位恢复数据](https://github.com/langchain-ai/langgraph/blob/5069018864d5f07dd862dce5deceed63de5523da/libs/langgraph/langgraph/pregel/_algo.py#L1299-L1318) 与 [成功步骤不重发](https://github.com/langchain-ai/langgraph/blob/5069018864d5f07dd862dce5deceed63de5523da/libs/langgraph/tests/test_pregel.py#L1008-L1033)|保留已成功的独立步骤。复用当前任务、冻结输入和 PostgreSQL 检查点，不引入图运行时或默认重试。|
|[Pydantic AI 2.85.0](https://github.com/pydantic/pydantic-ai/releases)|[校验失败占用修复次数](https://github.com/pydantic/pydantic-ai/blob/3ab4894bcb9284157f2c81db196d73a69d3de374/pydantic_ai_slim/pydantic_ai/_agent_graph.py#L9326-L9341) 与 [校验器上限](https://github.com/pydantic/pydantic-ai/blob/3ab4894bcb9284157f2c81db196d73a69d3de374/tests/test_agent.py#L596-L625)|只修正具体错误，已通过字段不得被无关改写。本地还要在概览和详述间共享上限，沿用现有模型注册、预算及未知费用阻断。|

## 交付记录

|范围|验证入口|变化与证据|运行状态|
|---|---|---|---|
|M1-07，关联 M1-04、M1-11，Web `6e44e86f`|直播详情的总结、时间轴|两场从只显示开头恢复到下表的章节数量，末章可搜索。见 [ADR-334](../adr/ADR-334.md)|已独立部署 Web。在后续 Web `e758a521` 再次登录复核通过|
|M1-07，新自动整场生成与接续|整场任务、报告来源和冻结引用|已验步骤保留，综合修复次数跨请求共享，缺项登记不会提前显示已恢复。见下方回归|后端仅离线和隔离库通过。未上线，未验证真实供应商质量|

### 已发布历史内容的浏览器验收

在北京时间 21:42:45 登录本机实际服务，22:05:03 在[并行发布的阅读页版本](M1-04/reading-states.md)重验。两遍结果一致。隔离 Chrome 只允许本机登录和读取，业务写请求 0、页面错误 0。两场均检查 1440×920 与 390×844，末章搜索命中，窄屏无横向溢出。录制文件、原始稿件和两份 V2 已发布报告均未改写。

|场次与正式版本|可读章节|首章与末章|时间轴独立定位条目|
|---|---:|---|---:|
|[27 日午场](http://127.0.0.1:8080/live/697109fc-55e0-4ec5-b614-9951675a2ceb) `8a8562a1`|34|被粉丝认出 → 巴菲特谨慎与危机援手|38|
|[29 日午场](http://127.0.0.1:8080/live/9b49fdcc-5796-4bb4-858b-62bb9747cd83) `078e577c`|25|隔夜外盘与亚太情绪 → 收官与剩余交易日|29，含 2 条简短回应|

两份汇编都显示「章节摘要」和「整场总结待补全」。正文不把原文摘录、占位语或同源重复段充作总结。时间轴保留每场 2 处已标注的摘录。未逐条播放核对全部音画，窄屏为桌面浏览器视口。27 日的概览曾达到单次输出上限，29 日的概览曾在数字纠错后缺少重点引用。原失败、费用记录和分章汇编保留，见[历史五场记录](M3-01/quality-delivery-1229.md)。

### 发布与录制保护

在本机发布锁内多次执行 `backend/.venv/bin/python -B scripts/check_live_recovery.py --service web`。21:38 预检无受保护对象，21:41 至 21:42 复检发现申明辉 B 站的直播会话、监控、未结束录制和有效租约。仅通过 `--no-deps --no-build --pull never` 切换 Web 静态文件，保留旧资源。Web 实例从 `534bd483f16f` 切换至 `15a1e1b06c9d`，核对 1944 个文件、51 个 HTTP 资源及 17 条路由。其他八个实例未变，录制器 `a28314ac2600` 启动时间、挂载不变，重启次数为 0。未操作 API、Worker、Scheduler 或录制器。

本机发布凭据在 `data/releases/summary-web-6e44e86f/web.verified.json`，同目录保存当次回退清单。22:01 后 Web 已由并行发布切至包含本次修复的 `e758a521`。如需回退，先持锁核对实际版本和门禁，再使用对应发布包的 `web.rollback.json`，不能直接覆盖后续发布。

### 生成与恢复的离线验证

- 新自动链首单冻结策略，保留同一场次、输入和报告基线的既有任务身份。旧任务、人工路径和已结束的历史专批保持原协议。已发布 PT-010 模板、服务配置、输出上限和原预算约束均未改动。
- 概览和详述参考冻结上限选择精简模式，共享最多一次额外修复。截断不携带残缺 JSON 重新生成。纯数字错误只合并被定位的错误句，保持其他内容、章节和原引用，再执行完整校验。若同时缺重点引用，保留一次完整纠错机会。
- 校验通过的请求按冻结输入、分组内容、运行编号和已用修复次数接续。概览已失败且每笔均有真实回执时，允许一次原定的详述使用分章与原句。详述部分失败时保留其余分组，跳过的组只记来源，报告标明待补全。任务中心在实际交付前保留失败状态。未知费用先阻断，人工保守核账不会使该失败自动取得后续外呼资格。
- 只读取两场当前 V2 的冻结稿和已有章节，在内存按原章节选取相邻语境，使用仓库默认路由做分页及请求编译。27 日 1448 条分成 7 页，29 日 970 条分成 5 页。按序拼回均与原输入完全一致。单页最大输入估计分别为 26884、26916，概览分别为 19171、16911，失败接续详述分别为 20858、18049，均低于程序的 46000 输入限制。估算只证明材料可编译，未向模型发送，不代表实际用量或输出质量。

### 回归与边界

- Web 执行 `pnpm --dir apps/web test`，103 个文件共 1615 项通过。修正测试文件的静态检查问题后，该文件再验 54 项通过，相关 ESLint、`format:check`、`api:check`、`docs:sync`、`docs:check` 和 `build` 退出 0。现行清单无变化。构建保留既有大文件提示。界面文档、任务上下文与现行清单 Python 检查 20 项通过。
- 隔离快照在 backend 目录执行 `PYTHONPATH=src:tests python -B -m pytest -q --disable-warnings -m 'not integration'`，下列 30 个文件共 511 项通过，退出 0。覆盖数字纠错、输入截断、断点重启、分组变化、同一综合阶段的修复上限、首中末组失败、旧任务、预算等待、保守核账、未确认费用、人工版本保护和未发布状态。

```text
tests/test_analysis_round_policy.py
tests/test_ai_strict_validation.py
tests/test_chapter_recovery.py
tests/test_chapter_scope.py
tests/test_entrypoint_imports.py
tests/test_pt010_chapter_coverage.py
tests/test_pt010_context.py
tests/test_pt010_density.py
tests/test_pt010_finance_focus.py
tests/test_pt010_page_delivery.py
tests/test_quality_summary.py
tests/test_summary_attribution.py
tests/test_summary_delivery.py
tests/test_summary_edition.py
tests/test_summary_handoff.py
tests/test_summary_leaf_budget.py
tests/test_summary_numbers.py
tests/test_summary_profiles.py
tests/test_summary_progress_snapshot.py
tests/test_summary_publication_status.py
tests/test_summary_stage_recovery.py
tests/test_summary_stages.py
tests/test_summary_synthesis_recovery.py
tests/test_summary_task_link.py
tests/test_task_context.py
tests/test_transcript_summary_plan.py
tests/test_web_current.py
tests/test_worker_charge_resume.py
tests/test_worker_charge_resume_gaps.py
tests/test_worker_charge_resume_stages.py
```

- 22:06:37 主线录制门禁无受保护对象。按 `scripts/test_m1_pipeline.sh` 的独立建库流程，仅用随机本机端口、1 核、512 MB 临时 PG17 和合成数据。执行 `python -B -m pytest -m integration -q --tb=short -x tests/integration/test_task_delivery_pg.py::test_delivery_projection_and_recovery_pg tests/integration/test_summary_handoff_pg.py tests/integration/test_worker_terminal_fence.py::test_summary_seal_is_atomic_and_fenced`。两平台状态、提交后唤醒、运行与检查点原子保存共 4 项通过，退出 0。无业务库迁移。
- 后端 11 个代码和测试文件的 Ruff 格式、静态检查及 mypy 通过。`scripts/validate_ai_contracts.py` 和 `scripts/adr_relations.py --check` 退出 0。仅做契约检查，没有真实评测。
- 开发期修复了概览保存后接续时丢失修复计数的问题。共享检查覆盖正文、搜索与复制、时间轴定位、自动规划、逐请求执行、账本回执、任务结果与恢复显示。具体改动见 Web 的 `digestText.ts`、`summaryLayout.ts`、`LiveSummary.tsx`、`LiveWorkbench.tsx`、`ReadingItems.tsx` 和后端的 `timeline/{analysis,summary_plan,summary_tasks}.py`、`ai/{runtime,summary_repair,validation}.py`、`summary_phases.py`、`runtime/{task_context,task_delivery}.py` 及对应测试。
- 本轮新增付费 API 调用 0，未建提示词草稿，未做 A/B。后端无数据库、接口或配置迁移。本轮止于离线验证。后续授权部署时须逐台核对 Worker 排空、费用和新旧任务兼容，回退同样遵守这些条件。新场首次生成、真实完整率、时延和账单须等后端上线及获准的自然样本再验。
