# M3-01 提示词工程评测、发布及回滚

> 以下按交付时间保留当时的功能、验收和部署证据。现行入口与证据展示见[提示词工程](../../design/ui-ux.md#711-提示词工程)和[ADR-266](../../adr/ADR-266.md)，阶段兼容见[ADR-299](../../adr/ADR-299.md)。真实评测与生产调用的许可边界见[评测与版本生命周期](../../ai/prompt-engineering.md#8-样本评测与正式版本生命周期)。

## 实施范围

用户于 2026-12-21 确认继续完成剩余功能，提前实施 M3-01 的现有场景离线开发，完整验收保留 M2-05 及 AI-14 质量门槛。本轮新增独立评测 Task、历史运行选择、同样本 A/B 输出并排、校验和费用记录、发布确认、回滚及执行日志。

- 离线模式支持输入冻结历史样本版本、同模型说明和导入的 A/B 输出，执行 Prompt Compiler、Schema 和领域规则，本地评测不会调用供应商。
- 真实模式优先支持 PT-025、PT-026，选择已验证的历史运行，精确重建输入和核验历史 envelope hash。当前 Worker 必须具有同一已结束场次的现有试用授权；用户提交本次评测费用上限，真实 A/B 共享原场次限额和系统预算。未授权、样本变化、模型配置变化或未知费用时停止。
- 测试只生成独立 Task 和运行追踪，不修改正式业务结果。已接入真实试用的模板须取得真实评测证据；离线回放不能代替真实质量验收。发布须人工确认并验证当前基线、候选和公共层的冻结版本，事务切换唯一发布指针。回滚生成新版本并保留历史。
- PT-026 队列冻结旧提示词状态可继续使用，旧结果不得覆盖较新结果，发布本身不会自动触发已完成原稿窗口的付费重跑。
- 不新增数据库表或迁移。真实模型调用需要明确授权，正式部署仍执行录制保护门禁。

## 主要文件

- backend/src/finintel/ai/prompt_review.py、prompt_admin.py、prompts.py、runtime.py、budget.py
- backend/src/finintel/entrypoints/worker.py、main.py、runtime/service.py、transcription/reading_layout_jobs.py
- apps/web/src/api/prompts.ts、schema.ts、pages/PromptReviewPanel.tsx、pages/PromptsPage.tsx
- openapi.yaml、ADR-158、提示词技术设计及开发计划
- backend/tests/integration/test_prompt_review.py、test_real_correction_pipeline.py、test_reading_layout_pipeline.py、apps/web/src/pages/PromptsPage.test.tsx、apps/web/scripts/test_prompts_browser.py

## 验收与限制

本阶段使用 Fake、HTTP Mock 及独立临时 PostgreSQL 17；真实供应商行为及质量、M2-05 的历史样本管理/业务结果重跑、AI-14 完整真实评测仍待正式验收。用户未批准新付费测试范围和额度，本轮真实供应商调用为零。

| 验证项 | 实际结果 |
|---|---|
| Python 编译及断点单测 tests/test_ai_prompts.py tests/test_reading_layout.py | 12 passed |
| 独立 PG17：test_prompt_review、test_prompt_admin、旧提示词导入/发布回滚、PT-025 HTTP Mock A/B 与低预算拒发、PT-026 原流水线和 HTTP Mock A/B | 7 passed |
| 前端 Vitest：提示词工程、页头、标签及词库 | 34 passed |
| TypeScript、目标文件 ESLint、Vite build、生成类型检查 | 退出码 0 |
| Chrome 保持沙箱，合成响应桌面 1440×900、手机 390×844 | 编辑、编译、A/B、标签关闭保护及布局通过 |
| OpenAPI、运行时、AI 及设计静态检查 | 136 路径、162 Schema、67 契约样本；58 任务、195 验收/POC ID、160 ADR 通过 |

实际验证使用独立源码快照，不混入成长中的其他博主功能改动。四次独立 PG17 启动前的正式录制保护复查均无非豁免保护对象；临时库已移除，未启动真实模型调用。无需新增迁移。正式发布与回滚需用户在界面确认，真实模型测试须使用当前已获授权的场次和明确额度；本轮没有真实样本质量得分。

正式 M3-01 保持 in_progress，待 M2-05、AI-14、AT-011 及真实模型质量验收后通过。

## 正式部署记录（2026-12-21）

- 发布提交 `8e0dab4`，仅依次更新 Worker、API、Web 的只读挂载，保留现网独立补丁和历史前端资源。API 补齐评测模块需要的校对输入、场次解析依赖，Worker 保留当前任务上下文实现。实际挂载见 `data/releases/prompt-review-8e0dab4`，回退基线见其中 `prior.json`。
- 发布准备、每次目标服务更新前和发布后只读门禁查询均为空，未使用申明辉豁免。更新前无 RUNNING 业务任务，未进行数据库迁移。
- 七个服务均健康。Collector、Scheduler、auth-egress、DB 容器 ID 和启动时间均保持不变。
- 正式 `/prompts`、入口 JS 和 CSS 均 HTTP 200，响应逐字节匹配构建。新增五类 API 路由确认已加载，未登录 GET 返回 401，发布/回滚无凭据 POST 返回 403。
- 正式 Chrome 页面仍要求本地密码，登录后业务界面及真实样本评测待验收。没有执行真实付费调用、修改正在使用的提示词或触发业务重跑。

## 草稿丢弃、两栏工作区和执行日志（2026-12-21，离线）

本节仅指本次增量，前文正式部署记录对应更早的版本。

| 验收项 | 本次验证内容 |
|---|---|
| AI-04、UI-018 | 已保存草稿经「版本历史」中的「···」二次确认后丢弃。接口校验会话、CSRF、ETag 和发布基线。并发重试只记一次审计。当前及历史发布版不可丢弃。默认历史、总数和编辑基线排除已丢弃项，新草稿继续递增版本号。 |
| AI-05、UI-019 | 已丢弃正文只读可查，不能新建预览或评测、发布及回滚。已排队的合成评测仍可按原快照完成，保留历史结果。 |
| UI-018、UI-026 | 左目录可收起，版本标记和历史按钮共用抽屉，模型变量抽屉内展开 Schema。未保存修改阻止丢弃。日志保留分页和刷新，按可用宽度切换表格或卡片，区分待对账费用，展开可见编译内容。 |

涉及后端 `ai/prompt_admin.py`、`ai/prompts.py`、`ai/prompt_review.py`、数据库状态约束和版本检查，前端 `PromptsPage.tsx`、`PromptVersionSheet.tsx`、`usePromptVersions.ts`、`PromptRunsPanel.tsx`、`PromptReviewPanel.tsx` 及 API 客户端。契约、样本、生成类型、ADR-158、提示词设计及交互规范同步更新。

### 验证记录

在隔离源码快照中执行，使用本机已有依赖、临时数据库和合成接口。以下最终命令均退出 0。

| 命令 | 证据 |
|---|---|
| 根目录 `bash scripts/test_m1_pipeline.sh --prompt-workspace` | 一次性 PG 17.12，升级到 `m301_0001`，82 张业务表，提示词管理、发布与丢弃、旧版服务共 3 项集成测试通过。另在空临时库执行 `alembic upgrade head`、`alembic downgrade m102_0003`、`alembic upgrade head` 通过。 |
| backend 下 `.venv/bin/python -m pytest -q tests/test_openapi_contract.py tests/test_ai_prompts.py tests/test_database_metadata.py` | 15 项通过。改动模块、迁移和集成测试的 Ruff、mypy 检查通过。 |
| apps/web 下 `pnpm exec vitest run src/pages/Prompt*.test.tsx --maxWorkers=1` | 12 项通过，含取消、失败重试、仅查看已丢弃项、未保存保护及日志详情。 |
| apps/web 下 `pnpm api:check`、`pnpm build`、定向 ESLint 与 Prettier | 类型及构建通过。构建保留主包和 HLS 分块体积提示。 |
| 根目录 `backend/.venv/bin/python apps/web/scripts/test_prompts_browser.py` | 保留 Chrome 沙箱，浏览器请求由合成接口拦截。1440、1280、820、390、320 五种宽度验证桌面和手机交互。 |
| backend 下依次运行 `.venv/bin/python ../scripts/validate_openapi_official.py`、`validate_runtime_contracts.py`、`validate_ai_contracts.py`、`validate_final_design.py` | OpenAPI 正式校验及静态契约检查，不代表实际业务验收。 |

### 迁移、回滚及运行边界

- `m301_0001` 仅扩展 `prompt_versions.state` 检查约束。正式数据库未迁移，未部署，未对实际草稿执行操作。正式更新涉及短时表锁且后端按角色校验数据库版本，须在获得正式迁移授权、重新通过录制保护门禁后协调版本。无已丢弃记录可退回旧约束。有记录时旧约束会拒绝降级，应保留新约束并向前修复。
- 隔离测试前只读检查正式库的直播会话、监控、未结束录制及有效租约，均无保护对象，未使用申明辉豁免。未启动真实平台或付费调用。
- 保留 M3-01 的 M2-05、AI-14、AT-011 和登录后真实环境验收。当前可独立继续 M1-02 主流程验证。

## 直播提示词与历史回放（ADR-189）

同一 B 站场次 `cf384e91-c578-4a1d-ad01-240a713ad96f`，通过只读 PostgreSQL 执行历史查询并运行结果投影。两版冻结 coverage 摘要前缀均为 `7d1a6a30`，模型均为 deepseek-flash。下表的字符数只统计详述正文。

| 报告 | PT-010 | 综述节数 | 补充节数 | 详述 | 与时间轴整段相同 |
| --- | --- | --- | --- | --- | --- |
| 第 3 版 | V5 | 4 | 3 | 常规，5 节，392 字符 | 0 |
| 第 4 版 | V6 | 5 | 5 | 精简，3 节，70 字符 | 0 |

V5 详述保留首本书往事、定价与年关结算。V6 详述仅留下券后价、未拆封签名和互动，较难从正文读清主要观点。两者的精简路径不同，不能单独评价提示词的因果效果。后续按相同模型配置和精简方式评测背景与论据完整性、事实一致性、跨段归纳和措辞可靠性。未调用供应商，未替换历史版本，未验收新版真实生成效果。

## 执行日志关联任务（2026-12-22，ADR-206）

用户确认执行日志需要区分所属任务并进入任务详情。`GET /prompts/{id}/runs` 现按任务尝试返回 `task_id`、`task_kind`、`content_title`、`creator_name`。页面展示任务中文名、内容、博主和短编号，并提供「查看任务」。没有关联任务时显示「未关联任务」。评测历史同样进入对应评测任务。无数据库迁移。提交 e45b45a5 后仅更新 API 与 Web。

| 命令 | 结果 |
|---|---|
| `bash scripts/test_m1_pipeline.sh --prompt-workspace` | 临时 PG17，4 项通过，退出 0 |
| `apps/web` 下 `pnpm exec vitest run src/pages/Prompt*.test.tsx --maxWorkers=1 --testTimeout=20000` | 15 项通过，退出 0 |
| `backend` 下 `.venv/bin/python -m pytest -q tests/test_openapi_contract.py` | 6 项通过，退出 0 |
| OpenAPI 正式校验、运行时契约样本、AI 契约静态检查 | 退出 0 |
| `backend` 下 Ruff、mypy 覆盖 `ai/prompt_admin.py` 与 `tests/integration/test_prompt_admin.py` | 退出 0 |
| `apps/web` 下针对改动文件的 ESLint、`pnpm api:check` | 退出 0 |
| 临时构建后 `PROMPTS_WEB_DIST=... python apps/web/scripts/test_prompts_browser.py` | 1440、1280、820、390、320 五种宽度通过，退出 0 |

首次全库 `pnpm lint` 失败，原因包括测试里的非空断言，以及当时工作区其他外部服务页改动。修正提示词测试后复跑 `pnpm lint` 与 `pnpm typecheck`，退出 0。部署前门禁无受保护对象，未使用豁免。登录后 PT-003 执行日志可区分场次与任务，并进入对应任务详情。

## 目录取消单一分类（2026-12-22，ADR-209）

用户确认当前业务模板同属受控试用，目录不再显示这一层分类。可见模板只属于一类接入状态时直接列出；同时存在受控试用和离线接入时仍按分组展示。模板详情继续显示接入状态。无数据库迁移。提交 9a65afb8 后仅更新 API 与 Web。

| 命令 | 结果 |
|---|---|
| `apps/web` 下 `pnpm exec vitest run src/pages/PromptsPage.test.tsx --maxWorkers=1 --testTimeout=20000` | 9 项通过，退出 0 |
| `apps/web` 下 `pnpm lint`、`pnpm typecheck` | 退出 0 |
| 临时构建后 `PROMPTS_WEB_DIST=... python apps/web/scripts/test_prompts_browser.py` | 1440、1280、820、390、320 五种宽度通过，退出 0 |
| 本地预览对接当前 API，打开提示词目录 | 5 个模板直列，无「受控试用」分组。搜索、切换模板和 390 宽度目录可用 |

## 执行日志收起密度（2026-12-22，ADR-208）

用户确认执行日志收起态改为两行，并将「查看任务」移到展开详情。收起时任务列第一行展示任务中文名、内容标题和博主，第二行展示短编号。展开后仍可查看供应商、结束时间和编译文本，并进入任务详情。评测历史保持展开后提供「查看任务」。无数据库迁移。提交 9a65afb8 后仅更新 API 与 Web。登录后 PT-003 收起态无「查看任务」，展开后进入对应任务详情。

| 命令 | 结果 |
|---|---|
| `apps/web` 下 `pnpm exec vitest run src/pages/PromptsPage.test.tsx --maxWorkers=1 --testTimeout=20000` | 8 项通过，退出 0 |
| `apps/web` 下 `pnpm lint`、`pnpm typecheck` | 退出 0 |
| 临时构建后 `PROMPTS_WEB_DIST=... python apps/web/scripts/test_prompts_browser.py` | 1440、1280、820、390、320 五种宽度通过，退出 0 |
| 本地预览对接当前 API，打开 PT-010 执行日志 | 收起态两行且无「查看任务」；展开后进入对应任务详情。390 宽度卡片布局可用 |

下列检查退出 0。前端运行 `pnpm api:check`、`pnpm typecheck`、`pnpm run build`、变更文件 ESLint 及 `pnpm exec vitest run --testTimeout=20000 --no-file-parallelism src/pages/SummaryHistory.test.tsx src/pages/Prompt*.test.tsx`，17 项通过。后端 Ruff、mypy 以及 `python -m pytest -q tests/test_{ai_prompts,scene_routing,summary_edition,summary_stages,openapi_contract}.py`，34 项通过。临时 PG17 使用 `python -m pytest -q --tb=short -m integration`，test_analysis_pipeline 和 test_transcript_final 共 6 项通过，首次未设置 M301_PROMPT_TEST_DSN 跳过的 test_prompt_admin 和 test_prompt_review 已另起临时库重跑，2 项通过。AI 契约、运行时静态检查和 OpenAPI 3.1.1 校验通过。本次工作区发布已登录核对提示词目录与执行日志；真实模型 A/B 或发布回滚未在本次执行。

## 调用证据归任务详情（2026-12-24，ADR-263）

提示词工程移除「执行日志」页签，版本发布依据继续保留在「评测与发布」。模型调用由任务详情承接：每次请求在预算预留时同事务保存实际发送的完整消息与摘要，首次请求、样本输入、工具结果和一次结构修复各自保留当时快照；费用对账继续使用原预留和账本。离线回放也记录实际 Fake 请求，历史调用保留空值并明确显示未保存。

- `m301_0002` 为使用预留增加可空 JSONB 提示词快照；当前运行时和健康检查版本同步到该迁移，正式数据库未迁移、未部署。
- 临时 PG17 从空库升级到 `m301_0002`，Alembic 复查无新操作；13 项 AI 运行时集成测试通过，覆盖多轮消息、首次请求、修复重试和与原费用账本的一一对应。
- 任务调用投影单测覆盖完整消息、消息摘要、宿主分类、缺失与损坏证据；工具返回仍保留实际 `user` 角色，只按固定运行时标记分类为工具结果。前端任务轨迹测试覆盖默认收起、实际角色与展示分类、修复上下文和旧记录提示。
- 最终构建使用合成接口在 Chrome 1440×900、1280×800、820×1024、390×844、320×700 五种宽度通过，逐宽度确认提示词工程不再出现执行日志入口且 A/B、草稿和标签保护正常。
- 本功能未调用真实供应商，不增加费用、路由、授权、发布或业务结果重跑；真实模型和登录后正式页面仍待验收。

### 正式迁移与部署（2026-12-24）

- 提交 `a9d0d01b` 已推送至 `origin/master`。发布目录 `data/releases/call-prompt-evidence-a9d0d01b-20261224` 从该提交的干净归档生成，Web 产物在快照内构建；未纳入工作区另一组在途前端改动。
- 部署前完整备份为 `backup/pre-m301_0002.dump`（30 MB，目录项 687）。一次性 migrate 将正式库由 `m103_0002` 升至 `m301_0002`，新增 `usage_reservations.prompt_snapshot jsonb`。首次 API 启动因恢复标记仍为旧版本被拒绝；随即执行新快照的一次性 recover，确认 82 张业务表、恢复标记 `m301_0002`、过期租约/取消或暂停尝试/未知副作用阻塞均为 0，再重建 API 后健康。
- 迁移前、恢复前和每次目标服务重建前的只读门禁均为 `PROTECTED=0 EXEMPT=0`，没有使用申明辉豁免。最终更新 API、Scheduler、Collector、主 Worker、两个批处理 Worker 与 Web 七个常驻服务；DB 与 auth-egress 实例未变。
- 部署后九个常驻容器均 healthy、重启次数 0。API 健康接口返回 `schema=ok:m301_0002` 和新的恢复 epoch；Web 首页及健康接口 HTTP 200，未登录任务接口 401。线上 Web 入口 SHA-256 与发布产物一致，线上任务页产物包含「编译后的提示词」，提示词页产物不含「执行日志」。
- 部署前后均无运行中任务；一个迁移前已存在的 `unknown` 费用预留保留待对账。本次部署没有调用真实模型，也没有写入提示词快照样本。

## 评测操作与历史分栏（2026-12-24）

用户确认“下播整场总结”继续作为提示词工程内的模板管理，模板名称和受控试用说明保留在目录与页头；评测操作与历史内容分开。

- 「评测与发布」只显示当前版本的评测、确认发布和回滚操作。草稿页把新建评测放在内容顶部；没有草稿的发布版不再重复显示“当前发布基线”卡片和编辑按钮。
- 「评测历史」独立为页签，展示该提示词的全部评测记录；新建评测完成后可直接从操作区进入历史查看结果，再返回确认发布。
- PT-010 的只读历史结果从评测操作区移到「评测历史」，界面名称改为「历史总结对照」。它仍只对照同稿已生成的总结，不创建任务、不调用模型，也不作为发布凭据。

验证使用合成接口与临时构建。`PromptsPage`、`SummaryHistory`、`PromptReviewTasks`、`TasksPage`、`BillingPage` 相关测试共 57 项通过；定向 ESLint、Prettier、差异检查通过。独立 Vite 构建成功，Chrome 沙箱开启时 1440×900、1280×800、820×1024、390×844、320×700 五种宽度通过评测、历史、发布确认、草稿保护和标签关闭保护回归。全项目类型检查仍被未纳入本次提交的费用阶梯配置类型改动阻塞，未计为本次通过。

### 正式部署（2026-12-24）

- 提交 `597a8804` 从干净归档构建 73 个静态文件，发布目录 `data/releases/prompt-review-layout-597a8804-20261224`。首次静态切换时并行发布将 Web 替换到 `a9d0d01b` 新挂载，旧目录上的切换被覆盖；该次尝试移入 `attempt1/`，不认定为生效发布。
- 最终只向 Web 当前挂载 `data/releases/call-prompt-evidence-a9d0d01b-20261224/snapshot/apps/web/dist` 追加新哈希资源并原子替换 `index.html`，没有执行 Compose、没有重建或重启容器，也没有数据库迁移。最终 Web 实例为 `de3a3987ac2c`，启动时间保持 `2026-12-23T19:10:11Z`。
- 写入前、写入后只读门禁均为 `PROTECTED=0 EXEMPT=0`，未使用申明辉豁免。最终九个常驻服务均 healthy、重启次数 0；写入窗口内 Web 与 Collector、API、Scheduler、DB、auth-egress 和三个 Worker 的实例、启动时间与重启数均未由本次操作改变。
- 发布包的 73 个静态文件与 Web 挂载目录、容器内文件逐一 SHA-256 一致；线上首页、容器首页和构建产物 SHA-256 均为 `caf89355…`，HTTP 200。API 健康接口返回 `status=ok`、`schema=ok:m301_0002`。未调用真实模型。
- 回滚无需迁移：先重新通过只读门禁，再把发布目录的 `previous-index.html` 原子恢复为线上首页，并用 `backup-current/` 恢复发生同名覆盖的旧 sourcemap；旧哈希资源继续保留。

## 评测动作移入页头与历史结果独立（2026-12-24）

用户确认去掉“评测与发布”页签，将新建评测放到保存草稿右侧，并把只读历史结果与评测记录分开；同时移除“受控试用”文案。

- 顶部只保留提示词正文、版本对比、编译预览和评测历史四个页签。页头操作依次为历史总结（仅 PT-010）、版本历史、放弃修改、保存草稿、新建评测，以及满足条件时出现的确认发布或回滚。
- 新建评测在未保存修改、已发布无草稿等不能发起的状态下保留按钮并禁用，提示先保存草稿或选择草稿版本；提交后自动进入评测历史。评测通过后在页头确认发布，历史版本可在页头回滚，原有确认说明和幂等保护保持不变。
- 评测历史只展示 A/B 评测记录、任务入口、两侧结果和发布证据。PT-010 的历史总结对照改为页头只读弹窗，不创建任务、不调用模型，也不作为发布凭据。
- 提示词页不再显示“受控试用”：业务模板在混合目录中统一标为“业务模板”，详情页不显示接入状态前缀；评测弹窗去掉“试用场景”措辞，外部服务场景的同一状态改为“已接入”。

验证使用合成接口与独立 Vite 构建：提示词相关 5 个测试文件共 23 项通过，场景路由 6 项通过；目标文件 ESLint、Prettier、Python 浏览器脚本语法与差异检查通过。Chrome 保持沙箱，1440×900、1280×800、820×1024、390×844、320×700 五种宽度通过页签、页头按钮相邻顺序、禁用状态、草稿、A/B、发布确认和标签保护回归。全项目 typecheck 仍被未纳入本次改动的费用阶梯配置类型定义阻塞，未计为通过。本次无 API、数据库或 Worker 变更。

### 正式部署（2026-12-24）

- 提交 `a02a6250` 先在独立分支完成构建与静态切换；并行任务随后把主线推进到 `99475767`。最终将该提交重放到最新主线，得到部署构建提交 `b1e0acd8` 与包含后续文档提交的 `cbea7bd4`；两者提示词源码一致，保留任务详情直达评测历史并展开指定记录的能力，再由 `b1e0acd8` 的干净归档构建 73 个文件发布。
- 最终发布目录 `data/releases/prompt-header-actions-b1e0acd8-20261224`。只向 Web 当前挂载 `data/releases/task-types-99475767-20261224/snapshot/apps/web/dist` 追加新哈希资源并原子替换首页，没有执行 Compose、没有重启容器，也没有数据库迁移。
- 写入前后只读门禁均为 `PROTECTED=0 EXEMPT=0`，未使用申明辉豁免。最终九个常驻服务均 healthy、重启次数 0；写入窗口内 Web、Collector、API、Scheduler、DB、auth-egress 和三个 Worker 的实例、启动时间与重启数均未变。最终 Web 实例为 `1c539b64c00e`。
- 合并主线后的 6 个测试文件共 29 项通过；发布包 73 个文件在发布目录、挂载目录和容器内逐一 SHA-256 一致。线上、容器和构建产物首页哈希均为 `4b54f414…`，Web 与 API 健康接口 HTTP 200，API 返回 `status=ok`、`schema=ok:m301_0002`。未调用真实模型。
- 回滚无需迁移：重新通过门禁后，将 `rollback-index-99475767.html` 原子恢复为线上首页，并恢复 `prompt-header-actions-a02a6250-20261224/backup-current/` 中被同名覆盖的原始资源；旧哈希资源继续保留。

## 评测历史收敛为发布证据清单（2026-12-24，ADR-266）

用户确认撤掉 PT-010 的“历史总结对照”，评测历史只作为发布证据清单，完整 A/B 结果只在任务详情展示；任务详情不再跳回评测历史。

- 提示词页移除 PT-010 页头“历史总结”按钮及弹窗，删除 Web 端 `SummaryHistory`、专用 API 封装和 `PromptReviewSide` 未用导出；`summaryStages` 的公共规则测试保留并迁到 `summaryStages.test.tsx`。后台 `GET /prompts/{id}/summary-history`、历史报告和数据库保持不变，不删除、不回填。
- “评测历史”当前草稿先显示发布证据状态：齐备及有效记录数、正在评测的任务或尚缺的评测类型。每条记录只保留状态、评测类型及阶段、基线 → 候选、真实模型或离线回放、时间、随发布提交标记与整行任务入口，不再展开双方输出、耗时、Token、费用或失败原因。
- 任务详情保留完整 A/B 结论、双方指标、原始输出、调用和费用；页头与结果卡不再提供“查看评测历史/评测记录”回跳，无报告时只说明本次未保存可展示报告。任务中心 → 任务详情、提示词页 → 发布证据清单 → 任务详情均为单向入口；`?view=history&reviewTask=…` 深链仍打开历史、将目标任务置于当前页首并高亮，新建评测同样高亮对应记录。

| 检查 | 结果 |
|---|---|
| `apps/web` 下 `pnpm exec vitest run src/pages/PromptsPage.test.tsx src/pages/PromptReviewTasks.test.tsx src/pages/summaryStages.test.tsx --maxWorkers=1 --testTimeout=20000` | 3 个文件、14 项通过，退出 0；覆盖无历史总结入口、分阶段编辑保留、证据摘要与紧凑行、不展开原始输出、任务链接、新建记录高亮、`reviewTask` 深链、任务详情完整结果与无回跳 |
| `apps/web` 下 `pnpm exec vitest run src/pages/TasksPage.test.tsx --maxWorkers=1 --testTimeout=30000` | 42 项通过，退出 0；任务中心列表与详情回归 |
| 定向 ESLint、Prettier 与 `pnpm api:check` | 9 个改动前端文件 ESLint `--max-warnings 0` 退出 0；Prettier 检查通过；OpenAPI 生成产物一致 |
| `pnpm typecheck` 与改动文件定向过滤 | 全量退出 2，剩余均为此前已有的 `ExternalServicesPage.test.tsx`、`ServiceRuntimeConfig.tsx` 费用阶梯 `tariff` 类型定义缺失；过滤到本次改动文件无错误，新增的 `PromptReviewPanel` 可选行问题已修正后复验 |
| 提交 `575bf5ae` 的隔离 Git worktree 执行 `pnpm exec vite build` | 退出 0，73 个静态文件，保留大包体积提示；38 个运行时文件与已跑浏览器回归的构建逐字节一致。无 Git 元数据的归档构建曾因 Tailwind 扩大扫描产生偏大样式，已弃用，未发布 |
| `PROMPTS_WEB_DIST=/Users/shenminghui/FinIntel-engineering/apps/web/dist backend/.venv/bin/python apps/web/scripts/test_prompts_browser.py` | Chrome 保留沙箱、合成接口，1440×900、1280×800、820×1024、390×844、320×700 五种宽度通过；覆盖证据摘要、紧凑任务行、真实 A/B 标记、无旧双方输出与无横向溢出 |

并行运行 6 个前端测试文件的扩围命令因 CPU 竞争出现 3 项 5 秒等待超时（均为未改动断言）；相关文件随后按上表单独/定向复跑全部通过，不把扩围命令计为全量通过。未调用真实模型，未改 API、Worker、数据库、提示词发布或费用。

### 正式部署（2026-12-24）

- 发布目录 `data/releases/prompt-evidence-575bf5ae-20261224`，运行时 Web 产物来自提交 `575bf5ae` 的隔离 Git worktree 构建，共 73 个文件；`commit.txt`、`web-release.sha256`、`web-container.sha256`、`previous-index.html` 与 `backup-current/` 均保存在发布目录。
- 只向当时 Web 当前挂载 `data/releases/summary-brief-da2a1917-20261224/snapshot/apps/web/dist` 发布：先写入 69 个新哈希资源并替换 1 个冲突 sourcemap，其余 2 个相同文件跳过，最后原子替换 `index.html`。未执行 Compose、未重启或重建任何容器，也无数据库迁移。
- 写入前后只读门禁均为 `PROTECTED=0 EXEMPT=0 TOTAL=0 RUNNING=0`，未使用申明辉豁免。九个常驻容器均为 healthy、重启次数 0，且实例 ID、启动时间与写入前完全一致；Web 实例为 `96b031bd4134`，启动时间保持 `2026-12-23T19:36:41.55856171Z`。
- 发布包 73 个文件与 Web 容器内对应文件逐一 SHA-256 一致；容器共有 142 个文件（保留原 73 个旧资源）。本机 `127.0.0.1:8080` 与局域网 `10.97.131.115:8080` 首页内容 SHA-256 均为 `ee9e6abbe02f538a4af10baa71d0e6e2d6868fa02a9344a3c4e93ec092bda860`，新提示词页资源 HTTP 200；API 健康返回 `status=ok`、`schema=ok:m301_0002`。
- 回滚无需迁移：重新通过只读门禁后，用发布目录 `previous-index.html` 原子恢复 Web 当前挂载的 `index.html`，再用 `backup-current/assets/hls-CYX9ichZ.js.map` 恢复被覆盖的原 sourcemap；本轮新增的哈希资源可保留。恢复首页 SHA-256 应回到 `707c9bf09191e8c3a8e4f14dd8fa01b2daab24595948df35fda3d5abbfca09bb`。

代码、离线回归与正式 Web 发布均完成；登录后的正式页面目视核对仍未执行，后续发布或回滚继续先过只读录制门禁。

## 2026-12-29 模型设置与新建 A/B 评测（UI-018）

本轮从 `a94ce7ad` 核对截图中的 PT-003 和 PT-010。原抽屉把总额、来源及金额拼进同一段文字，在半宽卡片内拆行。现在按模型和币种分别列出用量、合计及对应来源金额，沿用原金额格式与来源名称。任务中心与账单页保留原来的文字格式。模型参数集中编辑，人工对照保持展开，修改和保存失败在底部提示。A/B 弹窗标明基线和候选版本，提示两次调用共用额度，离线输出并排对照，窄屏按 A、B 顺序排列。见[页面说明](../../design/ui-ux/prompts.md)。

- 在 `apps/web` 运行 `pnpm typecheck`、`pnpm lint`、改动文件 `pnpm exec prettier --check`，以及仓库根目录对 `apps/web/scripts/test_prompts_browser.py` 运行 Ruff 检查和格式检查，均退出 0。
- 使用临时构建和合成接口，在保留沙箱的 Chrome 检查 PT-003 和 PT-010。1280×850、820×600（深色、减少动效）、390×844、320×700 共 8 组通过。检查金额、来源、横向溢出、阶段键盘切换、关闭返回、离线输出聚焦及底部操作。临时截图和日志位于 `/private/tmp/finintel-prompts.3pDE8Q`。
- `pnpm exec vitest run --maxWorkers=1` 首轮退出 1，1567/1571 通过。标签恢复、授权刷新及删除入口共 4 例失败，提示词相关测试均通过。原参数追加 `src/App.test.tsx src/components/AuthorizationActions.test.tsx src/components/DeleteRecord.test.tsx` 独立复跑 69/69 通过，退出 0。未改这三个文件，首次失败原因未确认。
- `bash apps/web/scripts/check_ui.sh` 构建成功，首轮 13/14 组通过，退出 1。820px 减少动效场景下，测试拉长编辑器后立即测量吸顶位置出现偏差。脚本等待高度过渡结束再测，保留原断言。用同一构建执行 `PROMPTS_WEB_DIST=<临时目录>/web backend/.venv/bin/python -B -u apps/web/scripts/test_prompts_browser.py`，1440、1280、820、390、320px 全部通过，退出 0。
- 只改 Web 展示与反馈，复用现有组件。没有修改接口、提示词、策略保存、模型调用或费用计算。未部署，未操作录制器，无迁移，回退本次 Web 改动即可。未做真机、登录后正式环境和真实模型验收。开发 Token 不可见，本轮无供应商调用。正式验收仍保留 M2-05、AI-14、AT-011 前置与授权要求。
