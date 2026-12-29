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
|M1-07，新自动整场生成与接续|整场任务、报告来源和冻结引用|已验步骤保留，综合修复次数跨请求共享，缺项登记不会提前显示已恢复。见下方回归|后端 `d814bf2c` 已在本机上线，运行包的合成输入验证通过。真实新场质量待验|
|M1-07，章节摘要排版，Web `a2ed4373`|直播详情的总结、检索与复制|复用整场专题卡片，保留待补全说明。27 日 34 章、29 日 25 章均逐章核对|主线 `2a2a9a62`，已单独部署 Web 并登录实测两场，见下方记录|
|M1-07、M1-11、M1-06，Web `0199ffce`|章节摘要、播放选项及 ADR 索引|恢复白底编号，修复字幕避让及两条决策关系|合入 `b48a1ae0`，只更新 Web，见文末实测|

### 已发布历史内容的浏览器验收

在北京时间 21:42:45 登录本机实际服务，22:05:03 在[并行发布的阅读页版本](M1-04/reading-states.md)重验。两遍结果一致。隔离 Chrome 只允许本机登录和读取，业务写请求 0、页面错误 0。两场均检查 1440×920 与 390×844，末章搜索命中，窄屏无横向溢出。录制文件、原始稿件和两份 V2 已发布报告均未改写。

|场次与正式版本|可读章节|首章与末章|时间轴独立定位条目|
|---|---:|---|---:|
|[27 日午场](http://127.0.0.1:8080/live/697109fc-55e0-4ec5-b614-9951675a2ceb) `8a8562a1`|34|被粉丝认出 → 巴菲特谨慎与危机援手|38|
|[29 日午场](http://127.0.0.1:8080/live/9b49fdcc-5796-4bb4-858b-62bb9747cd83) `078e577c`|25|隔夜外盘与亚太情绪 → 收官与剩余交易日|29，含 2 条简短回应|

两份汇编都显示「章节摘要」和「整场总结待补全」。正文不把原文摘录、占位语或同源重复段充作总结。时间轴保留每场 2 处已标注的摘录。未逐条播放核对全部音画，窄屏为桌面浏览器视口。27 日的概览曾达到单次输出上限，29 日的概览曾在数字纠错后缺少重点引用。原失败、费用记录和分章汇编保留，见[历史五场记录](M3-01/quality-delivery-1229.md)。

两场使用章节排版。`summaryLayout.ts` 的 `chapterLayout` 按顺序生成编号小标题与正文，不填充整场导语、核心结论和重点专题。`LiveSummary.tsx` 仅在对应内容存在时显示蓝色结论区和专题卡片。后端上线后历史 V2 仍保留这个版式。22:32 在并行 Web 发布后只读复查，当前首页、入口脚本、章节布局脚本及样式表均返回 HTTP 200，字节与部署包一致。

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
- 首轮后端工作止于离线验证。新增付费 API 调用 0，未建提示词草稿，未做 A/B。后端无数据库、接口或配置迁移。

### 追加授权后的本机后端发布

按 [ADR-334](../adr/ADR-334.md) 和 [M1-14](M1-14.md) 在本机 `finintel-demo` 持发布锁核验。使用实际运行包，只覆盖 `d814bf2c` 中各服务所需的 Python 文件。逐台执行 `backend/.venv/bin/python -B scripts/check_live_recovery.py --service <服务名>`，切换仅指定单一服务，使用 `--no-deps --no-build --pull never`。保留既有镜像、网络、业务配置、凭据引用和 OpenAPI 挂载。

- 在禁网容器验证候选包。分别从主 Worker 和批处理 Worker 的候选源码导入，核对模块所在目录。用 `.venv/bin/python -B -` 调用 `pytest.main`，参数为 `-p no:cacheprovider -o pythonpath= -q --tb=short tests/test_summary_synthesis_recovery.py tests/test_summary_stage_recovery.py::test_scanner_resumes_a_failed_v13_chapter_then_dispatches_overview_and_detail`。两套包各 21 项通过，退出 0。两台批处理的源码摘要相同。
- API 预检时遇到同机回放修复发布，舍弃原预检版本，在 `live-resume-9c3100d5` 的 API 上重做增量和禁网检查。22:27:51 核验 `b008cceb1f7c` → `9e0723346ef3`。启动期间健康页一度返回 502，随后本机 `/api/v1/health` 服务和数据库均正常。Scheduler 于 22:28:11 核验 `22da4a9833c3` → `93fc1e20afde`。随后另一项发布基于此版本更新巡检至 `d15ffa75bbf3`，已重新核对总结恢复代码和容器内状态判定。
- 本次总结部署未操作录制器。更新 API、Scheduler 时录制器为 `a28314ac2600`。同机独立录制修复于 22:29:11 将其更新为 `a46fd44826f1`，其三次门禁均无保护对象。按 `data/releases/live-resume-9c3100d5/collector.verified.json` 复核该次变更，重新核对全部 Worker、模板、费用和录制保护，更新检查凭据后再继续。

使用主线 `scripts/worker_rollout.py` 为每个服务单独执行预检，携带同一组 `--service`、`--env-file`、`--compose-file`、`--candidate-src` 和预检返回的 `--execute --expect-plan` 进行交接。逐台排空、核对费用及积压、切换、验证恢复接单，上一台通过再进行下一台。每次切换前后其余八个实例一致。三份 `data/worker-rollout/passed-*` 记录中积压和无归属费用均为 0。空闲切换不验证真实在途任务接续。

|服务|原实例|新实例|北京时间核验完成|交接目录前缀|
|---|---|---|---|---|
|batch-worker-1|`5afc5458674f`|`a740b4e1b431`|22:31:10|`passed-9cbf8dd24ee7`|
|batch-worker-2|`6e760d9b1fa6`|`0045d7dc4089`|22:32:30|`passed-e8de55aefdb0`|
|worker|`bcc402a9252d`|`df7db54c84e9`|22:35:02|`passed-c105e3a8ff0b`|

22:35:36 汇总复核通过，九个服务健康，录制器仍为 `a46fd44826f1`，重启计数 0。主 Worker 保留自动扫描，两台批处理 Worker 保留 `batch_analysis`。各实例用独立进程导入实际挂载的代码，在内存构造相同的合成场次，三台都为新场选择 `bounded-editions-v1`，首请求为 `chapter_page:0` 且幂等键一致。旧任务身份保持不变。核对已发布 PT-010 V36 正文摘要和账号模式，未调用执行器或派发业务任务。

对照 22:19:17 与 22:35:36 的只读快照，模型运行 25005 条、费用预留 25247 条、账本 25212 条、评测任务 78 条、整场任务 896 条、提示词版本 95 个（其中草稿 1 个）均未增加。两次未决费用均为 0。本次部署新增付费调用、A/B、提示词草稿和历史重算均为 0。

本机凭据在 `data/releases/summary-recovery-d814bf2c/delivery-334.json`、`worker-baseline-2.json` 和对应的 `<服务>.verified.json`。API 以 `summary-recovery-d814bf2c-r2` 的凭据为准。汇总表中的 Scheduler 源码摘要和完成时间指本次总结更新，最终实例的全量源码摘要另见 `live-resume-9c3100d5/scheduler.verified.json`。无需迁移。回退须先核对最新挂载，在发布锁内复查门禁并逐台排空，保留并行更新和已冻结任务，使用匹配的 `<服务>.rollback.json`，不得用早期整包覆盖后续修复。

待验项为后续符合授权的自然新场。按真实任务核对综合策略、概览和详述是否完整、失败后接续及原文引用、报告可读性、时延和费用。部署验收不计作新场质量通过。

### 章节摘要排版和两场实测（历史版本，已撤回）

12 月 29 日追加授权优化章节排版并部署，不修改报告、提示词或生成流程。对应 AT-005、UI-038。原有章节使用普通分节，完整总结使用专题卡片。按[直播阅读规范](../design/ui-ux/live.md)在 `summaryLayout.ts` 单独标识纯章节版，`LiveSummary.tsx` 共用专题卡片，保留章数、待补全提示和单列阅读。正常总结的专题仍按可用宽度排列。编号拆成色块后，复制整行再搜索曾漏掉结果，已在 `ReadingNavigation.tsx` 保留连续标题匹配，`LiveSummary.test.tsx` 覆盖 32 节和 42 节、检索、复制、去重及普通专题。

- 在 apps/web 执行 `pnpm lint`、`pnpm typecheck`、`pnpm docs:sync`、`pnpm api:check`、改动文件的 `pnpm exec prettier --check` 和 `pnpm exec vite build` 均通过，现行清单未变。构建有包体积提醒。`pnpm exec vitest run --maxWorkers=1` 通过 104 个文件共 1639 项。在 backend 执行 `.venv/bin/python -B -m pytest -p no:cacheprovider -q tests/test_web_current.py` 通过 4 项。
- `bash apps/web/scripts/check_ui.sh` 14 组通过，52 个运行资源与发布包逐字节一致。`test_summary_brief_browser.py` 用隔离 Chrome 和合成内容验证 390、1440 宽度的正常总结，两组通过。另跑 `test_live_lookup.py` 在 320 宽度因播放选项遮挡字幕断言退出 1，原线上包 `settings-design-a8c74b75` 在同一断言复现。该脚本后续项目未执行，暂缓播放器问题。
- 持发布锁核对主线 `scripts/check_live_recovery.py --service web`，准备、切换前后均无受保护对象。仅以 `--no-deps --no-build --pull never` 更新 Web，`d7c325a8ec5a` → `3415bdecf7ad`。22:53:50 核对 2189 个静态文件、52 个 HTTP 资源及 17 条路由，服务健康。其余八个实例未变，录制器 `4757334966c0` 的启动时间、挂载、重启计数 0 均未变化。
- 22:54:11 用隔离 Chrome 实际登录本机，打开上表两场。对 1440、820、390、320 像素四种视口逐章核对单列、绿橙交替编号、浅底、虚线、分点正文和横向溢出，均通过。两场末章单独搜索和带编号整行搜索均定位到正文。点击复制并在页面内存核对首末章、编号总数及待补全提示，未写系统剪贴板。业务写请求和页面错误均为 0。窄屏为浏览器模拟。
- 22:53:27 至 22:54:27 只读复核两份 V2 版本及正文摘要未变，模型运行、账本、预留、评测、提示词版本、整场任务均无新增。本机 `data/releases/chapter-cards-a2ed4373/` 保存 `web.verified.json` 和 `article-verify.json`。无迁移。如需回退，先持锁复查门禁与当前挂载，按同目录 `web.rollback.json` 仅回退 Web，保留后续并行更新。
- 无凭据快照的 `scripts/validate_final_design.py` 和 12 项任务上下文用例通过。合跑 `scripts/test_ui_docs.py` 与 `scripts/test_adr_relations.py` 时通过 10 项，决策关系索引测试失败 1 项。`scripts/adr_relations.py --check` 同样停在 `docs/adr/relations.md` 第 145 行。原始主线将系统设置 ADR-336 与两份既有决定的关系登记为「补充」，检查器只识别「局部修订」和「明确替代」。本次未更改该索引或校验器，保留待处理。

### 12 月 29 日 23 时 20 分恢复章节原样

按用户最新要求撤回 `a2ed4373` 的排版。`3172e4ae` 恢复 `LiveSummary.tsx`、对应测试、`ReadingNavigation.tsx`、`summaryLayout.ts` 和阅读说明。四个前端文件与改版前逐一比对相同。保留全部章节和普通待补全提示，正常整场总结沿用原样。`2f08025a` 修正 ADR-312、ADR-314 到 ADR-336 的两条局部修订关系，增加方向回归。`0199ffce` 修改 `PlaybackOptions.tsx`、`Playback.tsx`、`styles.css` 和 `test_live_lookup.py`。菜单向下展开会挡字幕时移至左侧，矮屏预览期间给字幕留出按钮区。三项合入本机主线 `b48a1ae0`。

- 在发布锁内使用主线 `scripts/check_live_recovery.py --service web`，准备、切换前后均无受保护对象。通过 `--no-deps --no-build --pull never` 独立更新 Web，`3415bdecf7ad` → `4e936bddae1f`。核对 2235 个静态文件、52 个 HTTP 资源和 17 条路由，健康检查通过。其他八个实例不变，录制器 `4757334966c0` 的启动时间、挂载及零重启记录不变。
- 在本机隔离 Chrome 登录后实际打开 27 日、29 日午场，1440、390 像素下均已恢复白底分节，编号分别连续到 34 和 25，末章搜索及复制入口通过。时间轴分别为 38 和 29 个入口。两份 V2 版本和正文摘要不变，模型执行、账本、预留、提示词版本、评测、整场任务计数变化均为零。凭据在本机 `data/releases/playback-restore-0199ffce/{web.verified,article-verify}.json`。无迁移，回退前重新持锁复核当前挂载与门禁，使用对应 `web.rollback.json`。
- Web 执行 `pnpm lint`、`pnpm typecheck`、`pnpm exec vitest run --maxWorkers=1`（104 个文件、1639 项）、`pnpm docs:sync`、`pnpm api:check`、Vite 构建、改动文件格式及静态检查，均通过。合成数据下 `test_summary_brief_browser.py` 两档通过。`check_ui.sh` 首次 13 组通过，编辑器定位断言退出 1，在最终静态包独立运行 `test_prompts_browser.py` 各档通过。
- 隔离 Chrome 读取部署包并使用合成视频，320×640 下菜单与双行字幕由重叠 24 像素变成相距 24 像素，增高到 844 后恢复下拉，相距 16 像素，再缩回重测通过。320、390、1440 的竖屏预览、字幕避让和返回断流通过。窄屏使用模拟视口，未验真机。
- `test_live_lookup.py` 完整运行及 `--player-only` 分别退出 1。旧包和本次包在 320×640 下收起画面均从 202 降到 180 像素，未达到降幅大于 32 的断言。两包的「回看缺口」中心均命中进度条。保留原断言与这两项未通过记录，未改动收起及回看缺口布局。新场总结质量与失败恢复仍待自然样本。
- 合并后在无凭据的源码快照执行 `scripts/adr_relations.py --check`（333 条 ADR、138 对关系）和 `scripts/validate_final_design.py`，均退出 0。合跑 `scripts/test_ui_docs.py`、`scripts/test_task_context.py`、`scripts/test_adr_relations.py`、`backend/tests/test_web_current.py`，27 项通过。

## 12 月 29 日 23 时 57 分两场午场补全

用户追加授权见 [ADR-334](../adr/ADR-334.md)。仅针对两份已发布 V2 时间轴分章，修复其缺少独立分章任务、常规接续不能复用的问题。提交 `6e9f6b64`，只更新两台批处理 Worker，逐台执行 `scripts/check_live_recovery.py --service` 和 `scripts/worker_rollout.py`，均无受保护对象，空闲交接通过。核验录制器指纹不变。回退包留在本机 `data/releases/noon-summary-6e9f6b64`，回退同样逐台排空。无迁移，保留原始报告、输入与失败记录。

|午场|父版本 → 当前版本|补生成任务（前八位）|账本金额（元）|原材料覆盖提示|
|---|---|---|---|---|
|27 日|8a8562a1 → 77a496bf|15afe31c、2bcf6d59、00e68bc7|0.16409388|3 条音频缺失、1 条媒体中断|
|29 日|078e577c → 7691b4cb|d08e76e4、7d7c1731|0.16248220|3 条音频缺失、1 条尾段未核验|

- 两场均为正式 PT-010 V36。复用 38 和 29 个已验时间轴窗口，分别含 4 和 3 个标注摘录。输入摘要、覆盖快照与原稿一致，保留 1448 和 970 条引用。五单全部成功，五笔已结、无未决。仅补概览与详述，无上游重算、评测或提示词变更。两场材料覆盖标记仍为 partial，整场综合均已完成。
- 在 backend 执行 `PYTHONPATH=src:tests .venv/bin/python -B -m pytest -q -p no:cacheprovider tests/test_noon_summary.py tests/test_quality_summary.py tests/test_summary_stage_recovery.py tests/test_transcript_summary_plan.py tests/test_quality_outline.py`，62 项通过。Ruff、mypy 检查通过，断言拆分后复跑新增 2 项通过。以上退出码均为 0。
- 本机 Web a31faa58，隔离 Chrome 1440×920 实际登录两场回放。主题摘要、核心结论、重点专题与详述均可读，无待补全提示、无页面异常。截图在本次会话交付目录 noon-V3。只验历史两场，不替代新直播自然验收。
