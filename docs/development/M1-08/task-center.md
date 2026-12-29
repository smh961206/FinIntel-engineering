# M1-08 任务中心与详情专项计划

2026-12-28 · [ADR-321](../../adr/ADR-321.md) · [FR-11.1](../../product/PRD.md#fr-111-任务中心与任务详情) · [交互分册](../../design/ui-ux/tasks.md) · [D11、D12](../../product/confirmed/research.md)

**九批开发与截图精简已合入 master，并在本机[完成 API 和 Web 部署](#本机独立发布)。[列表性能与登录后只读验证](list-performance.md)已完成，完整跨页验收待补。** 复用 [M1-08](../M1-08.md) 的任务、调用和交付证据。更多详情保留执行过程、调用信息、关联任务三区。输入与版本跟随结果和调用，复杂关系图暂缓。范围见[验收矩阵](#验收矩阵)，实测边界见[九批整体回归](#九批整体回归)。

## 上线及真实验收清单

- [x] **合入前**　复查最新主线和在途文件，按[回归记录](#九批整体回归)复测合并结果。核对旧链接、历史缺字段及新旧接口兼容性。
- [x] **上线时**　按 [R1 发布锁](../R1.md#并行开发与本轮交付核对)核对运行版本和回退包，按[部署门禁](../../architecture/deployment.md#开发测试部署保护门禁)逐服务复查。先 API 后 Web，分别用 `--no-deps` 切换并核验健康、接口与录制器不变。仅此专项无需切换 Worker 或录制器，无数据库迁移。回退时按同一门禁先还原 Web，再按需还原 API。
- [ ] **UI-037 / UI-041**　登录后用同名跨平台场次和长列表，验证筛选、翻页、状态计数、原行位置与键盘焦点。用已有任务核对同片五阶段、冻结稿差异、恢复前后及缺历史提示。
- [ ] **UI-042 / UI-037**　桌面与真机分别从直播进度进入任务中心、任务详情和费用明细。核对预留与尝试，回原任务后关闭抽屉，再回原直播核对展开项、焦点和逐字稿位置。另验待对账、错归属和失权，不触发付费重做。
- [ ] **UI-044 / UI-041**　从同一提示词版本分别查正式与评测记录，切换场次后回原版本。检查跨版本、空结果和评测样本归属。尚未接入的来源按矩阵单列，不能据此通过整体验收。

按路径记录服务版本、脱敏样本、设备、结果及未验原因。原句和主题直达、账单原行恢复及工程来源的剩余范围单独核验。

## 核对基线

立项时以主线 `41a2348f` 为基线，当时单场进度、直播筛选与契约改动仍在途。下表已按九批交付更新复用项，统计口径遵循 ADR-320。实际上线情况见 [R1 记录](../R1.md)。

| 复用项 | 现有能力 | 只补以下缺口 |
|---|---|---|
| [阶段归类](../../../backend/src/finintel/task_stages.py)、[交付判断](../../../backend/src/finintel/runtime/task_delivery.py) | 五阶段、历史兼容、材料和恢复核验 | 对照业务类型、原分片和可读版本。沿用 [单场进度](../M1-04/ai-progress.md) 同一快照和分母，禁止前端重算全场或合计重试 |
| [查询](../../../backend/src/finintel/runtime/task_filters.py)、[筛选](../../../apps/web/src/pages/TaskFilterFields.tsx)、[个人视图](../../../apps/web/src/pages/taskViews.ts) | 已有手选场次、分片、版本编号、提示词正式使用与评测、四项摘要、五项状态、三种布局和保存视图 | 版本按名选择，大类筛选。提示词与费用等须匹配同一运行。词库版本现仅限定校对输入，不能当作实际命中 |
| [直播](../../../apps/web/src/pages/live/sessionTasks.ts)、[评测](../../../apps/web/src/pages/promptReviewNavigation.ts)、[账务](../../../apps/web/src/pages/billingNavigation.ts) | 已有部分来源条件、评测历史锚点及账单返回 | 精确到原句、样本侧、尝试与请求。统一来源验证和恢复，不另设工程执行日志、路由栈或第二套账本 |
| [结果与抽屉](../../../apps/web/src/pages/TaskDetails.tsx)、[执行追溯](../../../backend/src/finintel/runtime/task_trace.py) | 结果先于概况、校对明细、评测对照、三分区定位、事件时间线、关联和账单已有实现 | 阶段特有证据、随结果核对输入与版本、分时统计。保留原有直接依赖、等待授权、重试后成功与历史缺失的真实补验 |
| [异常关注](../../../apps/web/src/pages/TaskExceptionReview.tsx)、[建议](../../../apps/web/src/pages/taskGuidance.ts) | 主线已有按条件归档和重新关注、处理导航、待对账优先 | 对齐列表、通知、直播和任务的影响及恢复说明。关注变更只影响关注统计和相关提醒，不能解除异常、清除缺口或允许重发 |

## 三批交付

以下三批是原计划的交付顺序，后文九批是实际开发记录，P0～P2 表示该专项内的重要性。已有证据可用就复用，缺证据的入口明确降级，不用模拟结果代替交付。各批单独登记离线、合入、上线与真实样本。

1. **范围与返回**。M1-08 先核对现有筛选、版本与可见范围契约，M1-10 接入来源条、分组和返回。P0 打通按场查任务、同分片全流程追溯、提示词版本使用记录和异常恢复历史。先验直播 → 版本交集 → 详情 → 调用 → 原位置。转写工程、词库工程复用同一来源规则，随入口所属任务上线。
2. **分类详情与统一异常**。P0 校对差异、原音原稿定位、总结发布失败、恢复与待对账提示。执行概况保留在结果后。P1 复用现有三区和结果补充输入版本、逐笔费用、评测定位和新旧版本结果对照。先用现有冻结记录验证，缺字段呈现具体限制。
3. **补足证据与关联列表**。P1 补识别热词、词库实际召回、上下文和采纳或拦截依据、分段边界、主题变化、实体提及及耗时分解。P2 按原业务进度接正式实体识别、消歧，暂缓复杂依赖图。已有时间线继续按原 P2 补真实样本，分时计算不得重复累加并发区间。任务侧增加证据不改变 ADR-320 暂缓的全场词库、热词和正式实体统计。

## 责任与依赖

以 [backlog](../backlog.yaml) 的正式及离线前置为准。以下是需要联合核对的接口与证据，不把协作方全部设为互相阻塞的前置。

| 唯一交付责任 | 依赖核对及交接 |
|---|---|
| M1-08 / UI-037 · 任务诊断 | 正式前置 M0-04、M0-05、M0-06 已通过。复用统一任务查询、状态与追溯。可先离线核对场次和版本可见性、旧响应及空结果，不等待 R1、R2、R4 开工 |
| M1-10 / UI-041 · D12-01～24 整体验收 | 正式仍待 M1-04、M1-06、M1-08。复用已有 R1 视图、来源与定位，承接跨页恢复和列表交互，不另做任务查询。离线可用既有契约验证，不能倒挂成 M1-08 前置 |
| M1-03 → M1-04 → M1-07 · 业务证据 | 转写、热词与校对由 M1-03 核对。窗口、主题与全场统计归 M1-04，总结版本与发布归 M1-07。正式链从 M1-02 起，保留 POC-04。UI-038 按 ADR-330 核对直播分析只读 |
| M1-11 / UI-042 · 直播来源 | 复用 M1-04 的阶段统计与 M1-10 的返回规则，联验 M1-07 总结。保留 M1-02 等前置，不另建进度弹窗。正文保持精简，原句查校对与章节定位使用上下文或进度入口 |
| M1-06 / UI-014、M1-09 / UI-029 · 账务与通知 | 费用依现有调用、预留和对账记录。M1-09 消费统一异常、恢复及关注口径，正式依赖含 M1-08，不反向要求通知先完成。未知结果和合并结算不拆分、不重发 |
| M3-01、M1-13 / UI-044 · 工程与评测 | M3-00 已有冻结版本能力。M3-01 负责提示词使用入口、版本和样本，完整评测仍待 M2-05。M1-13 尚未开始，承担 D11 工程联验，正式依赖含 M1-03、M1-06、M1-07、M3-01。现有任务查询不等待完整工程上线 |
| M3-02 · 正式实体 | 尚未开始，正式前置含 M1-04、M2-03、M2-06，保留 POC-08 传递门槛。先展示可核验的辅助提及，正式消歧随业务提供，禁止另建提取模型或把它设为校对前置 |
| M5-04 · 全量回归 | 保留 M1-08、M3-01 等直接前置及经 M4-06 等传递的整体验收。原有 73 项任务和 334 项确认范围不增号，同一证据按场景关联引用 |

## 首个可独立验证的增量

从 M1-08 已有只读查询开始。用同名跨平台两场直播、两个提示词版本、一次失败后重试、一个评测样本，交叉核对服务端任务集合、分组计数、返回原行和费用归属。先核对版本与场次过滤是否可直接复用，再确认仅缺选择器还是还缺来源字段。拒绝用当前版本填旧记录或用逐片请求拼全场。当出现越权、错场、统计与列表不一致或账单无法唯一归属时，停止相应跳转和验收，保留可查范围与原因。

## 验收矩阵

下列场景尚未整体验收，已覆盖范围见[九批整体回归](#九批整体回归)。每行沿用原验收号，避免与历史通过记录混淆。

| 验收与需求 | 必须复现的结果 |
|---|---|
| UI-037、UI-041 · D12-01～10 | 同名跨平台两场能明确区分。版本与场次交集、分片 0、跨片窗口、空筛选、来源失效、个人视图和翻页均不扩大范围。全场五阶段排除辅助、停用阶段和评测，组内计数只指本页。跨页核对唯一任务和聚合性能 |
| UI-037、UI-042、UI-044 · D11-03、08、10、14，D12-11～14 | 原句 → 校对逐处对照 → 原音和冻结稿 → 词库、热词、提示词版本 → 关联窗口和主题 → 原句。检验空识别、未修改仍计费、旧版仅有采纳数、人工覆盖、缺音频及无精确时间。不得从版本推测命中、从提及推测消歧 |
| UI-037、UI-041、UI-044 · D12-15～20 | 正式使用与评测分开，同一样本比较基线和候选，退化优先。费用 → 任务的指定调用 → 冻结配置 → 原账单，返回模板或目录时保留原版本和样本。验证同号、多次尝试、未知费用、多币种、合并预留、缺历史和无权限 |
| UI-037、UI-041 · D12-16～18 | 三区焦点、长文、局部重试及关闭恢复。新旧版并列、分项耗时和关联列表。直接依赖、替代、重做、仅同场逐类验证，未知时长与真实零可区分 |
| UI-029、UI-037、UI-038、UI-042 · D12-21～24 | 旧总结可读而本轮未发布、等待上游、授权、重试成功、归档与重新关注、费用未知跨入口一致。旧页冲突刷新。详情和直播业务页均不提交重做，保留版本保护，未上线批量能力不计通过 |

桌面和窄屏分别检查键盘、触屏、焦点、深色、长中文、刷新、跨标签、权限变化与返回。复用现有测试和隔离样本，不能用示意数据验收。后续如需改接口，先评审 OpenAPI、DTO、兼容样本和生成类型。无授权不新增采集、模型调用或持久化。共享任务筛选、直播统计、契约及生成类型由同一批协调修改，避免并行版本覆盖。此计划无迁移，回退展示保留历史记录。

## 文档核对记录

2026-12-28 仅核对文档。以下命令在隔离工作树使用仓库虚拟环境执行，退出码均为 0。

- `python scripts/adr_relations.py --check` 核对 318 条决策及 116 对关系。
- `PYTHONPATH=backend/src:scripts python -m pytest -q scripts/test_task_context.py scripts/test_ui_docs.py scripts/test_adr_relations.py` 通过 23 项。
- `python scripts/validate_final_design.py` 核对 334 项需求、73 项任务和 209 个验收及 POC 编号，依赖无环。逐项比较调整前后的正式与离线前置、授权、验收编号、主责范围和进度状态，均未改变。

上述结果只证明文档结构和映射通过，不能用作 UI-037、UI-041、UI-042 或 UI-044 新增场景通过的证据。

## 首批手选直播

2026-12-28，基线 `0e1f1e82`，仅在独立工作树开发 UI-037 的主动选场。复查 [开源接入规则](../open-source.md) 后，沿用 [场次分页](../../../apps/web/src/pages/useLiveSessions.ts)、[北京时间日期范围](../../../apps/web/src/pages/live/overviewRange.ts)、[任务条件与恢复](../../../apps/web/src/pages/taskListScope.ts) 和现有服务端查询。未引入外部项目、依赖或新接口。

- [选择器](../../../apps/web/src/pages/TaskSessionPicker.tsx)按需打开，关键词单独防抖，旧结果不能误选。支持区分同名场次、按发现日期查询、重试续页、重复游标提示。与任务创建时间各自生效。
- [列表](../../../apps/web/src/pages/TasksPage.tsx)保留普通条件和现有提示词版本编号过滤。手选后不伪造直播返回路径，切场丢弃上一场分片。非法或重复标识拒绝查询，关闭标签后只恢复合法地址。
- [桌面和窄屏回归](../../../apps/web/scripts/test_tasks_browser.py)发现旧脚本将待对账样本计入成功，且仍点击退役的「部分完成」。追查任务展示、分组、状态筛选及同类浏览器断言。逐项核验已完成和待对账，旧链接仍查待核验，模拟接口按单一状态或逗号分隔的状态集合返回匹配行。没有改动实际业务状态。
- 本轮不含从提示词工程一键查看使用记录、按正式与评测拆分、完整同片追溯或四区详情。下一步核对指定版本真实使用与评测样本来源。真实 PG17 聚合、登录后长场、真机、跨版本及实际账单仍待验。没有迁移或部署。回退撤下 Web 入口，原场次查询和历史数据保留。

### 离线命令与证据

- Web 使用 Node 22.22.0。离线安装缺缓存，已对照相同锁文件并复制本机现有依赖至隔离工作树，未修改依赖。以下 Web 命令在 apps/web 执行。
- `pnpm build`、`pnpm typecheck`、对改动文件执行 `pnpm exec eslint --max-warnings 0`、`pnpm docs:check` 均退出 0。文档用例 8 项通过，构建保留大文件提示。
- `python -B scripts/test_tasks_browser.py` 在保留浏览器沙箱的 Chrome 使用合成接口，六档宽度 320、390、768、1024、1280、1440 均通过，退出 0。覆盖选择器、任务行来源、状态和类型、普通及直播跳转、分片、统计与返回。Ruff 检查通过。
- 仓库根目录执行 `PYTHONPATH=backend/src:backend/tests python -B -m pytest -q backend/tests/test_task_filters.py`，5 项通过，退出 0。仅测路由和查询构造，未连接业务库。
- `pnpm exec vitest run src/pages/taskFilters.test.tsx src/pages/taskListScope.test.tsx src/pages/TasksPage.test.tsx src/pages/taskMetricReturn.test.tsx src/pages/taskNoticeReturn.test.tsx src/stores/closedTabPath.test.ts --maxWorkers=1` 六文件 179 项全部通过，退出 0。双工作进程首轮为 178 项通过、1 项等待既有日期弹窗「开始日期」超时，退出 1。未放宽断言和超时，串行未复现，保留并发时序风险。

## 第二批 · 提示词版本使用记录

2026-12-28，独立工作树同步主线 `2023ef8b`，对应 M3-01 入口与 M1-08 查询，覆盖 UI-037、UI-041、UI-044 中的版本与用途范围。沿用现有提示词目录、版本读取、任务筛选、标签状态与选场组件，未引入新的执行日志、队列、供应商或第三方依赖。

- [提示词工程](../../../apps/web/src/pages/PromptsPage.tsx)从已保存版本进入。来源限定为目录或模板详情，校验模板归属、目录可见性和版本状态。返回保留版本、编辑页签和本次工作区的编译样本，已有未保存副本优先。评测历史到单条任务的返回仍走原链路。
- [任务列表](../../../apps/web/src/pages/taskListScope.ts)可切换用途，选场取交集。清除普通筛选、清除本场和移除版本范围分别生效。非法链接、模板错配、缺回执不能静默扩大查询。地址及关闭标签记录都不携带样本和正文。
- [列表接口](../../../openapi.yaml)新增可选 `prompt_usage`，与 `prompt_version_id` 成对请求并回显。未指定用途时保留原先的运行匹配。与现有任务查询共用可见性、游标、计数与摘要。禁止用最近 100 条评测历史或当前加载页代表全部任务。
- [正式使用](../../../backend/src/finintel/runtime/task_filters.py)查登记服务的非模拟业务运行及其实际提示词版本，排除评测。没有可靠服务登记的历史记录不能确认正式使用。评测查冻结的基线或候选，也支持有运行证据的旧评测。两类都按任务去重。模型及费用筛选只匹配同一运行，排队和回放记录不能证明发生了付费。
- 未部署，无数据库迁移。上线时先 API 后 Web，回退先撤下 Web 新入口，再回退 API。其他对话若同时改动契约，须合并 OpenAPI 后重新生成类型。未验真实登录数据、长场性能、真实供应商调用、实际账单、真机与完整样本侧定位。后续优先做同分片跨阶段追溯，复用当前场次和版本范围。

### 第二批离线验证

- 根目录 `PYTHONPATH=backend/src:backend/tests python -B -m pytest -q -p no:cacheprovider backend/tests/test_task_filters.py backend/tests/test_openapi_contract.py` 通过 13 项，退出 0。改动的后端文件 Ruff 和 mypy 均通过。
- `bash scripts/test_m1_pipeline.sh --prompt-workspace` 在独立临时 PostgreSQL 17.12 通过 5 项，退出 0。[新增场景](../../../backend/tests/integration/test_prompt_admin.py)核对同任务多次运行、模拟与 Fake 排除、冻结基线、候选、历史评测、模型交集和摘要计数。数据均为合成，未使用在运数据库。
- Web 在 apps/web 执行 `pnpm api:generate`、`pnpm api:check`、`pnpm build` 和改动文件 `pnpm exec eslint --max-warnings 0` 均退出 0。构建保留大文件提示。
- `pnpm exec vitest run --maxWorkers=1 src/pages/{[pP]rompt*,[tT]ask*}.test.ts* src/stores/ src/test/webCurrent.test.ts src/test/experience.test.ts` 最终 20 个文件、323 项通过，退出 0。含[版本联查](../../../apps/web/src/pages/promptUsage.test.tsx)、旧接口、手选场次与版本独立清除、恢复预览、无效来源、评测历史与通知返回。首轮 319 项通过、4 项失败。定位到预览输入按版本隔离后，保存草稿换号误清空样本。复查保存、切换、丢弃与返回，只有同模板当前编辑保存成功时才将样本传给新草稿。其余 3 项为通知与评测页面等待超时或元素未出现，另一次单测也遇到 5 秒超时。维持原断言和时限，串行复测未复现，并发负载下仍有时序风险。
- `python -B scripts/test_prompts_browser.py` 在保留自身沙箱的 Chrome 通过 1440、1280、820、390、320 五档屏宽，退出 0。合成接口核对从目录进入正式使用、键盘切换评测、两类空态、返回原版本、无横向溢出及原有草稿和评测操作。首轮及保存样本修复后的最终构建均通过。
- 同步已提交主线 `bf2f3c0e` 后，仅在独立分支按段保留 ADR-320 上线记录与 ADR-321 任务范围。重新执行 `pnpm api:check`、`pnpm build`、上述后端 13 项、文档脚本 23 项与静态设计校验通过。Web 用 `pnpm exec vitest run --maxWorkers=1` 复测 promptUsage、taskListScope、PromptReviewTasks、PromptsPage 和 closedTabPath 五个测试文件，105 项通过，退出 0。此处只复测所列范围。
- 同步后的 `pnpm docs:check` 为 7 项通过，1 项失败，退出 1。用 `git archive bf2f3c0e` 单独复现相同失败，直播收藏组件 BookmarkActions.tsx 的媒体固定色缺少例外登记。已确认该组件、体验测试和一致性规范与该基线一致。相关修订由直播分支处理，本批不纳入其在途文件。

## 第三批同片跨阶段追溯

2026-12-28，M1-08 / UI-037，覆盖 D12-01～14 的分片定位和证据核对部分。独立工作树基线 `8d9479c8`。复用已有[追溯接口](../../../backend/src/finintel/runtime/task_trace.py)、五阶段归类、直播分段窗口与任务中心状态。新增[同片读取](../../../backend/src/finintel/runtime/task_slice.py)和[抽屉视图](../../../apps/web/src/pages/TaskSliceTrace.tsx)，没有新增依赖、业务任务或数据写入。

- 从可见转写或校对任务解析场次、段和分片，保留片号 0。直播转写沿用第 1 段，校对以实际分片记录为准。转写尚无产物时只核对同片转写任务。普通分片筛选和「仅同场」关系保持原口径。
- `GET /tasks/{id}/trace?section=slice` 按阶段分页，每个任务只列一次，含当前任务。总数、来源校验与本页共用一次证据聚合。主窗口只证明覆盖，相邻窗口须有本片版本输入。主题和总结按运行输入、结果版本来源或引用锚点追查，区分原稿、校对稿及输入、产出、引用。没有证据就不按时间、同场或现行版本补齐。辅助、停用阶段和评测不计入五阶段。
- 详情快捷入口与「更多详情 → 关联任务」共用按需读取。支持前后页、局部重试、进入其他任务并返回来源分片。入口、焦点和降级规则见[交互分册](../../design/ui-ux/tasks.md#只读任务详情)。保持既有三分区，四区改版另行验收。
- [隔离库用例](../../../backend/tests/integration/test_task_slice.py)覆盖同号跨场、不同段、跨窗邻文、旧稿与人工新版、仅同场、重复运行、结果引用、隐藏任务与场次、跨任务游标和末页空结果。[页面回归](../../../apps/web/src/pages/TaskSliceTrace.test.tsx)覆盖按需读取、跨阶段返回、翻页重试和错场保护。[浏览器脚本](../../../apps/web/scripts/test_task_detail_browser.py)检查六种宽度、快捷定位与 Esc 焦点恢复。
- 本批没有迁移或部署。独立发布时先 API 后 Web，回退顺序相反。未验登录后的真实历史数据、长场查询延迟、真机和跨入口原句定位。运行清单与结果均缺少版本证据的旧任务无法确认用稿。UI-037 仍在进行，UI-041、UI-042 保留独立联验。下一步为校对逐处差异与输入稿版本对照。

### 同片追溯的离线验证

功能提交 `d167dc00`，在独立分支同步主线 `ef46d8f2` 后复测。保留主线的待核费用说明、已补交分类和播放重点接口。以下命令均退出 0，使用模拟业务数据，未连接生产库或外部供应商。

| 范围 | 检查与结果 |
| --- | --- |
| 数据与读取 | `bash scripts/test_m1_pipeline.sh --ai-progress` 在临时 PG17.12 通过 10 项。`python -B -m pytest -q -p no:cacheprovider backend/tests/test_task*.py backend/tests/test_openapi_contract.py` 通过 138 项。变更的后端文件通过 Ruff 检查、格式检查和 mypy |
| Web | 在 apps/web 执行 `pnpm api:check`、`pnpm docs:check`（8 项）及 `pnpm build`。构建仍有既有大包提示。合并前本次页面文件通过 ESLint 与 Prettier 检查 |
| 组件与返回 | `pnpm exec vitest run --maxWorkers=1 src/pages/TaskSliceTrace.test.tsx src/pages/TaskTrace.test.tsx src/pages/TasksPage.test.tsx src/pages/taskListScope.test.tsx src/pages/promptUsage.test.tsx` 通过 141 项。合并前多次联跑出现首屏等待失败（退出 1），同片文件单跑 4 项通过。保留原等待时限和断言，合并后的五文件联跑通过 |
| 浏览器 | `python -B scripts/test_task_detail_browser.py` 使用隔离 Chrome、构建产物和模拟响应。320、390、768、1024、1280、1440 像素及原生缩放回归通过 |

## 第四批校对逐处差异与输入稿版本对照

2026-12-28，M1-08 / UI-037，覆盖 D12-13 校对对照部分。功能提交 `2b0eb151`，独立分支同步主线 `549c7c53` 后补全文点选及键盘回归。沿用已有任务详情、直播阅读校验、文本比对、复制与页签组件，无新依赖、写操作或模型调用。

- [读取与版本核验](../../../backend/src/finintel/runtime/task_correction.py)在任务详情的 `result_detail.correction_versions` 返回原稿编号与修订号、本次结果修订号、当前版本关系。沿用 `version_id` 标识本次结果。按任务登记版本检查场次和分片，先确认 `raw_asr` 输入唯一，再核对文档、版本和分片。不能把邻片上下文、人工新版或重新转写稿当作本次输入。任务与结果分片矛盾时列表与详情均不展示错片正文。原稿不明时仍保留已核实的结果。
- [修改位置](../../../backend/src/finintel/transcription/correction_evidence.py)沿用直播阅读的整组重放。核验原稿码点、区间、词对及最终全文，成功才返回 `edits[].start/end`（左闭右开）。旧词对没有位置时仍可单独查看，只有采纳数时保留计数。未证实的候选、私有字段不进入比较。不会从文字变化反推词库命中或费用。
- [逐处对照](../../../apps/web/src/pages/TaskCorrectionCompare.tsx)与[全文视图](../../../apps/web/src/pages/TaskResultText.tsx)共用定位。前端按码点复核，不能完整重放时仅做文本差异。查看第几处与已采纳数分别计算。全文点选或回车可转到对应位置。交互与兼容说明见[任务详情](../../design/ui-ux/tasks.md#只读任务详情)。
- 无数据库迁移。上线先 API 后 Web，回退反向。未部署，未验真实登录、历史缺证比例、长场性能、真机与实际账单。UI-037 保持进行中，直播原音精度与定位、词库实际召回、上下文、候选拦截及正式实体联查仍按原分工验收。下一项可独立开发异常恢复历史。

### 校对对照离线证据

以下命令退出 0。用隔离库和合成响应验证，不访问真实平台。同步主线只涉及 Web 与文档，随后复测 Web 并核对文档快照。

| 范围 | 命令与结果 |
| --- | --- |
| 后端 | 改动文件的 Ruff、mypy 通过。`python -B -m pytest -q -p no:cacheprovider backend/tests/test_task*.py backend/tests/test_openapi_contract.py backend/tests/test_transcript_evidence.py backend/tests/test_real_correction.py backend/tests/test_correction_inputs.py` 通过 188 项，有 Starlette TestClient 依赖弃用提示。[采纳重放](../../../backend/tests/test_task_correction.py)覆盖重复词、错位、重叠、越界、不完整和缺位置 |
| 临时 PG17.12 | `bash scripts/test_m1_pipeline.sh --auxiliary-display` 通过 9 项，按 integration 标记未选 3 项。[冻结结果回归](../../../backend/tests/integration/test_task_result_context.py)核对原始输入换版、人工新稿、跨场多来源、错分片、原稿编号冲突及 Unicode 位置 |
| Web | apps/web 下 `pnpm api:check`、`pnpm docs:check`（8 项）、`pnpm build` 和改动文件 ESLint、Prettier 检查通过。构建保留已有大包提示。`pnpm exec vitest run --maxWorkers=1 src/pages/{TaskCorrectionCompare,TaskSliceTrace,TaskTrace,TasksPage,taskListScope,promptUsage}.test.tsx` 通过 148 项。见[校对对照回归](../../../apps/web/src/pages/TaskCorrectionCompare.test.tsx) |
| 浏览器 | `python -B scripts/test_task_detail_browser.py` 使用隔离 Chrome 和构建产物。320、390、768、1024、1280、1440 像素及原生缩放回归通过。核对两份版本、人工更新提示、前后切换、全文回车定位、分栏与窄屏。见[浏览器脚本](../../../apps/web/scripts/test_task_detail_browser.py) |

## 第五批统一异常与恢复历史

2026-12-28，M1-08 / UI-037，D12-21～24 的只读诊断部分。独立分支同步到主线 `f68196d9`。复用既有尝试、交付核验和抽屉，无新依赖、任务、事件或后台写操作。

- [异常记录](../../../backend/src/finintel/runtime/task_issues.py)给现有任务上下文增加可选 `issue_history`。列表只对本页多次尝试的任务批量读取，返回次数和是否重试后交付。详情按任务、尝试终态和可展示的错误码归并所有留存尝试，按末次尝试倒序。失败和失联分开，缺码逐条展示，缺结束时间不补写。不从相似文字推断相同根因，不跨任务合并。暂停、授权及预算等待产生的中止和取消只保留在执行记录。最新尝试成功且结束、任务已交付、有过失败或失联才标重试后交付，不断言自动或手动。
- [后继核验](../../../backend/src/finintel/runtime/task_delivery.py)复用 ADR-316 的恢复依据，保留原失败和统计。详情可选 `recovery_task_id` 只给同场可见且已经核验的后继。首测发现同一失败可同时匹配跨工作流的分章补齐和本工作流的正式发布，已优先选本工作流。已有换版关系仍用 `replacement_task_id`。隐藏任务或场次不暴露恢复编号，待核优先。没有可见编号时仍说明已核验结论。
- [异常与恢复历史](../../../apps/web/src/pages/TaskIssueHistory.tsx)将原错误、原缺失输入和首末尝试放入「执行过程」。在列表和详情区分本任务重试、后继补交、换版、归档和待核。后继与原任务双向导航校验目标与场次，不接受外部返回地址。直播进度共用登记原因，通知只给三种尚未解除的等待提醒补充当时的条件。未修改通知生成、解除、已读、任务调度、重新处理或账务。
- 仅离线验证。历史尝试不全时不能还原全部次数或准确恢复时刻。多任务间只追溯已有凭据的后继。未知原因、真实登录长场、通知自然恢复、费用核对与真机仍待验证。UI-037 进行中，M1-09 通知、M1-10 跨页和 UI-038 写操作保留独立验收。没有数据库迁移或部署。上线先 API 后 Web，回退顺序相反。下一项可在现有详情抽屉内补「输入与版本」。

### 异常与恢复的离线证据

| 范围 | 验证与结果 |
| --- | --- |
| 后端 | 修改文件 Ruff、格式及 mypy 检查通过。`python -B -m pytest -q -p no:cacheprovider backend/tests/test_task*.py backend/tests/test_openapi_contract.py backend/tests/test_live_delivery_scope.py` 通过 154 项 |
| 临时 PG17.12 | `bash scripts/test_m1_pipeline.sh --ai-progress` 通过 17 项。[双平台交付测试](../../../backend/tests/integration/test_task_delivery_pg.py)覆盖扩窗、跨工作流、隐藏场次和任务、跨页 27 次异常后成功、缺码隐去原文、同码失联与失败分开、缺结束时刻、暂停或取消后成功不计失败重试 |
| Web | apps/web 下 `pnpm api:check`、`pnpm docs:check`（8 项）、`pnpm typecheck`、改动文件 ESLint 和 Prettier 检查、`pnpm build` 通过，保留大包提示。`pnpm exec vitest run --maxWorkers=1 src/pages/{TaskIssueHistory,taskGuidance,taskNoticeReturn,NotificationsPage,TasksPage,TaskTrace,TaskSliceTrace,TaskCorrectionCompare,live/ProgressPanel}.test.*` 共 213 项通过。首轮只读检查将带「恢复」的按钮识别为写操作，入口改为「查看异常记录」。并发复测时通知的「录制诊断」链接一次未在时限内出现，原断言和时限保留，串行复测通过。见[交互回归](../../../apps/web/src/pages/TaskIssueHistory.test.tsx) |
| 浏览器 | `python -B scripts/test_task_detail_browser.py` 用隔离 Chrome、本地构建和合成响应回归 320、390、768、1024、1280、1440 像素及原生缩放。新增场景在 320、1440 核对旧错退出主栏、后继链接、首末尝试、抽屉不横溢与 Esc 焦点返回。见[详情脚本](../../../apps/web/scripts/test_task_detail_browser.py) |
| 文档 | 按暂存快照执行 `scripts/adr_relations.py --check`、任务上下文、UI 文档及 ADR 关联测试 23 项和 `scripts/validate_final_design.py` |

以上最终检查退出 0，未连真实平台或触发付费调用。

### 与调用故障分类合并复测

功能提交 `c86bf345` 后，主线 `12b5fed5` 已包含 M1-14 调用故障分类。在独立分支处理 `_attempt_dto` 冲突。逐次记录和异常汇总共用 [code_for](../../../backend/src/finintel/call_diagnostics.py)，先按已登记原因细分，回退只保留格式合规的错误码。历史分组的可选 `label` 仅取已登记中文解释。旧任务的故障提示不再追加到已恢复或归档的范围。保留主线新增的调用巡检、发布保护和播放器代码。

- 上述后端测试加 `backend/tests/test_live_guardrails.py backend/tests/test_chapter_scope.py backend/tests/test_summary_stage_recovery.py`，共 237 项通过。Ruff 与 mypy 通过。隔离 PG17 重跑 17 项通过，新增同一 `ANALYSIS_FAILED` 下模型结构不符和 JSON 解析失败的逐次错误码与分组一致性断言，均未暴露原始异常文本。
- Web、浏览器与暂存快照检查按上表复测。合并仅指主线已提交版本进入独立分支，不改变主线和已部署版本。

## 第六批任务中心与详情精简

2026-12-28，M1-08 / UI-037，覆盖 D12-04、07、11、16～18。本批按最新简化要求取代早期增加第四区的计划，保留执行过程、调用信息、关联任务，暂缓复杂关系图。复用现有分段选择、搜索框、按钮和弹窗焦点管理，无新增依赖。

- 窄屏把五个常用状态排成一行，类型和搜索并排，历史计数从「全部统计」展开。按内容分组时标题和博主只在组头显示，行内保留类型、分片、短编号和状态，读屏仍能识别来源。固定样例在 390 像素首屏可见完整第一条，320 像素可见首条状态。
- 费用直达调用信息，只有费用待核时保留对账提示，避免误导用户查找异常。异常记录直达执行过程，按 Esc 回到触发按钮。仅单次正常交付且没有异常或待核的执行明细默认收起，失败、多次尝试和待核明细仍展示。

### 离线验证

以下 Web 命令在 `apps/web` 执行，最终退出码均为 0。浏览器使用本机构建、隔离 Chrome 和模拟响应。

- `pnpm exec vitest run --maxWorkers=1 src/pages/*[Tt]ask*.test.*` 共 14 个文件 252 项通过。先前与构建并行时，`taskListScope.test.tsx` 在加载任务页时等待超时，未进入筛选步骤。保留断言和时限，串行复跑通过。
- `python -B scripts/test_tasks_browser.py` 和 `python -B scripts/test_task_detail_browser.py` 覆盖 320、390、768、1024、1280、1440 像素，含统计展开、分组、费用定位、执行明细与键盘返回。详情另验 Chrome 原生缩放 100%、200%、125%、100%。两个脚本通过 Ruff 检查与格式检查。
- `pnpm typecheck`、变更文件 ESLint 和 Prettier、`pnpm docs:sync`、`pnpm docs:check`、`pnpm api:check`、`pnpm build` 通过。现行清单无差异，构建仍有大分块提示。

仅改 Web 展示与交互，无接口、数据库迁移、调度或计费变更。回退本批 Web 改动即可。未部署，未做真实登录、手机真机、真实账单和全仓回归。下一步可用长标题和长列表样例复核从外部入口返回后的位置和焦点。

## 第七批长列表返回定位

2026-12-28，M1-08 / UI-037，覆盖 D12-10 的任务列表部分。详情返回原列表时，工作区已能恢复滚动距离，但长列表重排后焦点丢失。用 25 条同名任务复现，从第 17 条打开详情，刷新后任务移到第 9 条，切回任务中心时原行未获焦点。

- 复用标签状态和原有游标恢复。普通点击或按 Enter 打开任务时，记录来源范围、页码、任务编号和行在工作区内的位置。返回只用一次，按编号核对原页实际渲染的链接。按内容、按类型和平铺共用同一入口。
- 已改变条件、原行不在当前页或不可见时，不替选同名任务，不追加请求寻找。触摸、滚轮、按键、点击或焦点移入搜索等操作优先。新窗口快捷键不记录返回位置。
- 只改任务列表，沿用现有标签与分页组件，无新依赖或接口。无迁移，回退本批 Web 改动即可，旧版忽略这一项标签状态。未部署，真实账号和手机真机未验，下一步可用已有长场样例核对直播来源的往返。

离线复测均退出 0。Web 在 `apps/web` 执行。

- `pnpm exec vitest run --maxWorkers=1 src/pages/*[Tt]ask*.test.*` 共 14 个文件 257 项通过。新增第二页续读、任务移出、范围改变、搜索接管和滚动中断五种情况。
- `python -B scripts/test_tasks_browser.py` 隔离 Chrome 和模拟响应，列表布局六档宽度通过。长列表另验 1280 像素的键盘打开、详情刷新、平铺重排和标签返回，以及 390 像素的内容分组展开、点击和浏览器后退。两者均聚焦原任务，行顶偏差不超过 2 像素。
- 变更文件 ESLint、Prettier、Ruff 检查及格式检查，`pnpm docs:check`、`pnpm api:check`、`pnpm build`（含类型检查）通过，保留构建分块较大的提示。

## 第八批直播进度与任务详情往返

2026-12-28，M1-08 / UI-037，复核 D12-10 的直播来源与返回。UI-041、UI-042 仍由对应任务统验。本批只修复已有跳转，不扩展单场进度功能或播放器。

- 简版进度的任务链接原先先关闭弹窗，丢失返回记录。阶段结果、计数、查看任务和当前总结任务改用已有的进度返回记录。旧响应缺少明细时也能回到仍存在的原入口。详情页沿用场次校验，手选场次、评测、其他场次不增加返回入口。
- 「返回直播」保留原弹窗、展开项、入口焦点与阅读位置。「定位分片」等显式目标此前被原弹窗遮挡，现优先显示目标。继续校验来源任务和版本。原任务不再可见时不按名称或时间猜测。
- 768 像素宽的离线样例中，录像索引就绪后页面上方增高，原已选中的文字移出视口。现等索引加载结束再定位目标行，手动滚动取消定位。保留原有分页上限与无录像提示。

以下 Web 命令在 `apps/web` 下执行，最终退出 0。

- `pnpm exec vitest run --maxWorkers=1 src/pages/*[Tt]ask*.test.* src/pages/live/{LiveWorkbench.transcript,LiveProcessing.partial,ProgressPanel,LiveWorkbench.resume,useTaskResultOrigin}.test.tsx src/pages/LivePage.test.tsx` 共 20 个文件 461 项通过。含已结束直播经简版进度核验历史恢复、手动接管及录像索引延迟。模拟 DOM 不实现媒体加载，不作为真实播放验收。
- `python -B scripts/test_processing_browser.py` 隔离 Chrome，只读合成响应。1440、768、390、320 像素浅色及 1190 像素深色通过。逐字稿读到分片 109，展开分句分段后经校对待对账计数、任务列表和任务详情返回。核对场次、类型、计数条件、入口焦点、展开项和阅读区滚动距离。再次进入详情定位分片 119，确认无旧弹窗覆盖，目标进入视口。
- `pnpm typecheck`、`pnpm build`、`pnpm docs:check`、`pnpm api:check` 与改动文件 ESLint、Prettier、Ruff 检查通过。保留大分块构建提示。

沿用已有标签、任务来源校验、阅读位置及弹窗，无新增依赖、接口、数据库迁移或调度变更。回退本批 Web 改动即可。未部署，真实登录、真机、实播及付费账单未验。后续可在现有样例上核对费用明细返回任务及直播的连续路径。

## 第九批费用明细返回原任务和直播

2026-12-28，M1-08 / UI-037，复核 D12-10、D12-20 的任务侧返回。复用 M1-06 用量与费用、现有任务标签和调用抽屉。UI-041 的跨入口整体验收保留。

- 390 像素宽时，任务的单笔预留已查到，但「定位调用」在首屏外。按任务编号进入时滚到调用记录，按预留编号进入且有唯一可定位记录时直接聚焦「定位调用」。用户接管或页面已定位后，加载和轮询不再移动焦点。
- 单笔预留此前只核对预留编号，合成样例可返回另一任务的明细。沿用现有范围校验，来源和账单均有任务编号时同时比对。发现不符时隐藏记录、总数与分页，提供重试或移除范围。没有任务归属时保留可见账单，不补造任务入口。
- 任务标题回正文。按预留定位时，在原任务核对可见调用，关闭后可直接返回直播进度。沿用既有任务和直播归属校验、预留与供应商请求分开核对的规则，合并预留不拆算费用。

以下离线检查在 `apps/web` 下执行，最终退出 0。

- `pnpm exec vitest run --maxWorkers=1 src/pages/*[Tt]ask*.test.* src/pages/settings/BillingPage.test.tsx src/pages/settings/ExternalServicesPage.test.tsx` 共 16 个文件 298 项通过。覆盖任务归属错配、首次定位、搜索与滚动中断、刷新不抢焦点、跨页调用、失权和空结果。
- `python -B scripts/test_processing_browser.py` 隔离 Chrome、只读合成数据。1440、768、390、320 像素浅色及 1190 像素深色通过。按任务查费用后点标题回原任务，再从单笔预留按 Enter 定位调用。两次尝试模型、时间和短编号相同，核对命中的第二次尝试和完整预留编号。按 Esc 还焦，返回原直播进度，核对展开项、原入口及逐字稿滚动位置。
- `python -B scripts/test_external_services_browser.py` 模拟设置与费用页四档宽度回归通过。配置操作仅作用于合成响应。变更文件 ESLint、Prettier、Ruff、`pnpm docs:check`、`pnpm api:check`、`pnpm build`（含类型检查）通过，构建仍提示部分分块较大。

仅修改费用页呈现和归属核对，无新增接口、存储、依赖、费用写入或数据库迁移。回退本批 Web 改动即可。未部署，真实账号、账单、手机真机及全仓回归未验。后续可按已有验收范围复核历史任务记录缺失时的降级提示。

## 九批整体回归

2026-12-28，M1-08 / UI-037。独立分支 `cc41267d` 与主线 `c8388dbe` 临时合并，候选树 `cadf42d9`。在导出目录验证，未改动主线。覆盖 UI-041、UI-042、UI-044 的任务侧路径。以下为专项结果，未连接在用数据库、真实供应商或登录账号。

| 核对项 | 命令和结果 |
|---|---|
| 任务、提示词、直播、通知、账单与标签状态 | 在 `apps/web` 运行 `pnpm exec vitest run --maxWorkers=1 src/pages/{*[Tt]ask*,[pP]rompt*,LivePage,NotificationsPage}.test.* src/pages/live/{LiveWorkbench.transcript,LiveWorkbench.resume,LiveProcessing.partial,ProgressPanel,useTaskResultOrigin}.test.tsx src/pages/settings/{BillingPage,ExternalServicesPage}.test.tsx src/stores/ src/test/{webCurrent,experience}.test.ts`，32 个文件 649 项通过 |
| 查询、投影、交付、契约与提示词 | 根目录设置 `PYTHONPATH=backend/src:backend/tests:scripts`，运行 `python -B -m pytest -q -p no:cacheprovider backend/tests/test_task*.py backend/tests/test_openapi_contract.py backend/tests/test_live_guardrails.py backend/tests/test_chapter_scope.py backend/tests/test_summary_stage_recovery.py backend/tests/test_live_delivery_scope.py backend/tests/test_transcript_evidence.py backend/tests/test_real_correction.py backend/tests/test_prompt*.py backend/tests/test_auxiliary_task_display.py`，427 项通过。相同命令改选 `backend/tests/test_web_current.py backend/tests/test_entrypoint_imports.py`，10 项通过 |
| 隔离 PG 17.12 | `bash scripts/test_m1_pipeline.sh` 分别传 `--ai-progress`、`--prompt-workspace`、`--auxiliary-display`，分别通过 17、5、9 项。最后一组按标记未选的 3 项已包含在上行的 427 项中 |
| 代码与契约 | 变更文件 Ruff 检查与格式、后端 mypy、Web ESLint 和 Prettier 通过。Web 的 `pnpm docs:check`、`pnpm api:check`、`pnpm build` 通过。保留构建分块过大、测试环境媒体加载未实现和 Starlette 弃用提示 |
| 隔离 Chrome | 在 `apps/web` 以 `python -B scripts/test_<名称>_browser.py` 运行 `tasks`、`task_detail`、`prompts`、`processing`、`external_services`。合成响应，分别覆盖 6、6、5、5、4 档宽度，含窄屏、原生缩放、深色及连续返回，最终均退出 0 |

首轮详情脚本退出 1。退出对照后两次独立取值跨过工作区重排，1024 像素复现时依次为 772、756，同一帧均为 756。[详情脚本](../../../apps/web/scripts/test_task_detail_browser.py)改为同帧取值，保留宽差小于 2 像素和结果在概况上方的断言，六档复测通过。核对任务列表及其他退出对照入口，未发现相同重排问题。只改测试和文档，无运行代码变更。回退本轮不影响业务数据。

## 截图复核与界面精简

2026-12-28，M1-08 / UI-037。以独立分支 `52d109cf` 为起点，按用户提供的六张截图复核。第六批已收起历史统计和单次正常执行记录。本次继续减少重复信息，沿用现有筛选、焦点和返回规则。

- 列表取消第二层标题，选场与更多筛选移到页头。历史数字按需展开，分组收展或平铺排序跟随视图切换。首轮在 320 像素下第一条状态被分页栏遮住，合并控件行后恢复。保留桌面控件对齐及触屏操作区检查，修正窄屏搜索提示截断。
- 主结果按钮与更多详情同高，执行概况取消外框。侧栏用分隔线保留三区，时间线同一事件尽量排一行。版本和模板按需展开。单笔已结算且无合并请求时省去一致的合计，未决、合并请求和差异保留明细及合计。
- 同页多个关系按完整任务编号合并，优先展示明确关系，保留同场等附加关系。分组不改变服务端关系数和分页，不按短编号或标题去重。跨页仍可能看到同一任务。
- `apps/web` 下运行 `python -B scripts/test_tasks_browser.py`、`python -B scripts/test_task_detail_browser.py`、`python -B scripts/test_processing_browser.py`，隔离 Chrome 合成响应分别通过 6、6、5 档宽度，最终退出 0。新增同排排序、按钮等高、单笔调用和重复关联断言。复核了键盘、原生缩放、深色及直播经费用回原任务、原直播。
- `apps/web` 下 `pnpm exec vitest run --maxWorkers=1 src/pages/*[Tt]ask*.test.* src/pages/settings/BillingPage.test.tsx src/pages/live/{LiveWorkbench.resume,ProgressPanel,useTaskResultOrigin}.test.tsx src/test/{webCurrent,experience}.test.ts` 通过 20 个文件 327 项。变更文件 ESLint、Prettier、Ruff、`pnpm docs:check`、`pnpm api:check`、`pnpm build` 退出 0，保留打包分块大小提示。根目录 `python -B -m pytest -q -p no:cacheprovider backend/tests/test_web_current.py` 通过 4 项。

本次只涉及 Web、测试和对应说明，无接口、账务、数据迁移和新依赖。回退本次 Web 即可。未部署，真实账号、真机和实际账单待按[上线清单](#上线及真实验收清单)核验。

## 本机独立发布

2026-12-28 19:52（北京时间），M1-08 / UI-037。远端 master 从 `c8388dbe` 合入 `52a781a3`，合并提交 `d723502b`，文件树 `6f5b2916` 与预检一致。仅发布 API、Web，不切换录制器、Worker、Scheduler 或数据库，无迁移。

- 隔离合并版执行 `pnpm api:check` 与 `pnpm build` 退出 0，保留大分块提示。对待发布包用隔离 Chrome 和合成响应重跑上文任务列表、详情、直播、提示词及设置费用五个脚本，均退出 0。原 Web 主线构建 48 个非映射文件与在用包一致。
- 按[整体回归](#九批整体回归)合并后端两组 pytest 命令，合并源码 437 项通过。API 以在用包为底，保留与主线不同的 14 处源码，仅更新 12 个任务相关 Python 文件，挂载合并版 OpenAPI，含在用接口已有的单场进度和异常归档声明。在用镜像断网导入 API 工厂通过。实际候选源码 433 项通过，4 项失败，退出 1。用切换前源码复测 `test_summary_stage_recovery.py` 为 30 项通过、同样 4 项失败，均为 `test_page_citation_repair_runs_once_in_real_agent_loop` 的数字和引用数上限场景。未改总结生成，不将该项记为通过。
- 持发布锁逐服务运行主线 `scripts/check_live_recovery.py --service api` 和 `--service web`。抖音存在直播会话、监控、录制运行及有效租约，仅放行独立更新。使用 `--no-deps --no-build --pull never` 先后切换。API 330 个源码文件及契约、Web 426 个文件含历史缓存资源均与发布清单一致。HTTP 核对当前 49 个非映射文件、四个入口及健康检查，九服务健康，其他七个实例不变。
- 录制器 `c7d3e4003078` 启动时间、零次重启、网络及挂载不变。19:53:09～19:54:21 同一录制运行保持 RECORDING、租约有效，音频序号 114 → 121 → 128，媒体时长继续增加，19:51:41 起未登记新断点。未核验独立视频分片或整场完整性。
- 本机证据 `data/releases/m108-d723502b-Sbkcx6/` 的 `preflight.json`、分服务核验、`verified.json` 与 `post-*.json`。回退先按门禁复查，按需先恢复 Web 再恢复 API 旧挂载，保留其余服务。登录后真实跨页、账单与真机仍按清单待验。

## 更多详情的宽度与分区定位

2026-12-28，M1-08 / UI-037。截图中的顶部导航被限制在 384px，结算状态跟在较长的计价说明后，默认宽度会把「已结算」拆到两行。定位按钮原先只移动焦点，未标明当前分区。

- [抽屉](../../../apps/web/src/pages/TaskDetails.tsx)复用现有右侧弹窗和正文滚动，顶部三个入口等宽填满可用区域。点击、键盘、费用直达、同片追溯及手动滚动同步视觉标记和 `aria-current`。初次加载或末区较短，无法滚到顶端时，保留标题仍在视口内的显式定位。窄屏全屏，桌面沿用 440px 和最多 840px。
- [调用行](../../../apps/web/src/pages/TaskTrace.tsx)共用供应商与状态行，费用和用量按项换行。检查普通与密集分组、单笔去重、合并结算、待对账、提示词与冻结模板。消息数靠近展开箭头，触屏展开按钮至少 44px。其他右侧面板不使用这套分区定位，未改公共弹窗。复用现有组件，无新增依赖。
- [组件测试](../../../apps/web/src/pages/TasksPage.test.tsx)验证唯一当前入口和目标焦点。[隔离浏览器](../../../apps/web/scripts/test_task_detail_browser.py)用合成响应复现两笔长计价调用，验证结算状态单行、宽度切换保留提示词、正文无横向溢出、分区定位与关闭还焦。首次复测发现 1024px 费用直达时加载布局变化会覆盖高亮，已修复并回归。
- 本轮仅改 Web 展示和交互。没有改变费用、执行时间、请求次数或任务接口。离线阶段未访问真实平台、未触发外部计费，无迁移。后续本机发布见下方记录，UI-037 仍在进行。

复核使用 Node 22.22.0。下列最终检查退出码均为 0。

| 检查 | 结果 |
|---|---|
| `pnpm --dir apps/web build --outDir <临时目录>`，`FININTEL_UI_BUNDLE=<临时目录> backend/.venv/bin/python -B apps/web/scripts/test_task_detail_browser.py <截图目录>` | 主线 7444f105 加本次修改。320、390、768、1024、1280、1440px 通过，脚本另验对照视图的原生缩放。构建保留已有大包警告 |
| `pnpm --dir apps/web test src/pages/TasksPage.test.tsx src/pages/TaskTrace.test.tsx src/pages/TaskSliceTrace.test.tsx src/pages/settings/BillingPage.test.tsx --maxWorkers=1` | 与 Chrome 并行时 5 项等待超时，分开后费用页通过，首次加载任务列表仍偶发超时。沿用同片追溯测试的路由预加载，未修改断言与等待时限，主工作区最终串行 142/142 |
| `pnpm --dir apps/web docs:check`、`pnpm --dir apps/web typecheck`、改动文件的 ESLint、Prettier、Ruff 检查和 `git diff --check` | 文档检查 8/8，其余通过。未跑全库回归 |

### 任务抽屉本机 Web 独立发布

2026-12-28 21:32（北京时间），按本次用户授权将 `7d408704` 推送到 `origin/master`，仅更新 `finintel-demo` 的 Web。以在用 `ccda9caa` 为基线，保留旧静态资源。并行的任务刷新与后端优化未随本次切换。

- 初次归档缺少仓库外层的交接客户端、类型声明和设计令牌，类型检查失败。将这三项从同一提交补齐后，`pnpm --dir apps/web build` 及隔离 Chrome 的 `test_task_detail_browser.py` 均退出 0，发布包六种视口通过，接口为合成响应。
- 持发布锁复核原镜像、配置、挂载和回退清单，切换前后 `backend/.venv/bin/python -B scripts/check_live_recovery.py --service web` 均退出 0，四类对象均为零。以 `up -d --no-deps --no-build --pull never --wait` 仅替换 Web，实例从 `8b9a4d6877bf` 变为 `bccfccbf1f91`。九个服务健康，其他八个实例不变。录制器 `c7d3e4003078` 的启动时间、零次重启、挂载、镜像和网络均不变。
- 容器清单 611/611，当前非映射资源 HTTP 摘要 49/49，五个前端入口含反馈任务路径均返回新入口文件。健康检查与数据库正常，监听保持 `127.0.0.1:8080`。登录后真实任务、费用往返和真机触控待验。
- 本机证据在 `data/releases/m108-drawer-7d408704-Y694IE/web.verified.json`。回退前重新持锁复核当前运行版本与 Web 门禁，核对 `rollback-web.json` 和 `web.rollback.json`，仅恢复原 Web 静态目录。若已有后续发布，先核对差异，避免覆盖新版本。
