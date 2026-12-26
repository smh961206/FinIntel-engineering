# M1 直播主流程完成度审计

2026-12-26，北京时间。代码基线 `4e00d91e`，部署目标 `finintel-demo`。范围为 M1-02、03、04、06、07、08、09。按个人长期项目的严格标准 L3 复核。以下记录汇总现有实现和本轮证据，不替代各验收条目或用户审批。参见 [验收追踪](traceability.md)、[任务依赖](backlog.yaml)、[进度](progress.yaml) 和 [ADR-302 待审方案](../adr/ADR-302.md)。

**结论**　七项均有已上线能力，七项整体仍为 `in_progress`。查到 1 项正式数据展示错误，8 项离线可复现缺口，2 项代码风险需补充集成验证。没有发现本轮上线后已经发生漏录、重复扣费或真实用户数据泄露的证据。没有新增实播可用于排除这些风险。

## 正式环境核对

- 17:26 复查，9 个常驻容器健康。API、Collector、Scheduler、主 Worker 和两个批处理 Worker 的 287 个受版本控制的 Python 文件逐一比较 SHA-256，均匹配本次基线。Web 挂载 `f0506e5c`，核对 234 个前端源码文件及通过本机网关读到的 40 个入口、JS 和 CSS 资源，一致。此项未核对镜像内全部第三方依赖。另一个会话的未提交开发文件排除在外。
- 16:38:24 上线至本轮检查没有新增场次或运行。抖音和 B 站各 1 个启用账号均未开播，最近观测有效。五阶段均有独立成功时间。12 月 19 日以来按检测时间统计，抖音 50 场、B 站 17 场，含历史中断及已退出处理范围的记录。两平台最后一次检测到新场次均在 12 月 25 日，旧样本不计入新版自然验收。
- 管理中心已发布 / 已加载登记一致，ASR 为 1 / 1，Flash 和 Pro 均为 2 / 2，共享凭据为 1 / 1。只查版本号。全局已加载登记不能证明每个进程均能发起该模型请求。按真实流水可归属的模型为 Flash 和 ASR，未见 Pro 结算样本。
- 仓库提示词清单 1.6.5，API 与三台 Worker 的只读挂载清单 1.6.4，未同步的源模板包括 PT-010、PT-027。[发布快照读取](../../backend/src/finintel/ai/prompts.py#L382) 从数据库取正文，从清单取模板定义。数据库已发布 PT-003 V8、PT-010 V31、PT-027 V6。三版发布后未找到关联新业务调用，不能断言已实际生效或仍在使用旧正文。下一次常规构建同步清单，下一场按实际 AgentRun 的冻结版本核对。
- 本次使用只读事务及脱敏聚合，不访问供应商或历史媒体，不重发、不核账、不变更预算。复查录制保护时受保护对象 0，未使用豁免。未部署、重启或迁移。

## 模块清单与依赖

| 模块与验收项数 | 已实现或已验证 | 仍需验收、开发或处理的问题 | 尚未通过的直接任务前置 |
|---|---|---|---|
| [M1-02 录制](M1-02/completion-audit.md) · 24 | 双平台按账号监控、录制、封存和续录，已有旧版实播 | 见问题 3～5、9。新版各平台连续两场、自然断流、多路实播、重启、72 小时及硬配额证据待补 | 无 |
| [M1-03 转写与校对](../../backend/src/finintel/recording/recovery.py) · 7 | 已有实际转写、校对、分段及空识别恢复 | 见问题 6～8。AT-004 需核对故障期间录制独立、恢复和费用，跨场自动校对与实体编排仍待验证 | M1-02 |
| [M1-04 工作台](../../apps/web/src/pages/LivePage.tsx) · 6 | 逐字稿、时间轴、回放、覆盖率、总结和导航均有代码及旧样本 | 见问题 9～11。补真实登录、窄屏回放、断线恢复、引用和索引一致性 | M1-03 |
| [M1-06 外部服务](M1-06/managed-runtime-release-20261221.md) · 4 | 正式目录、版本、调用准入、分时价目、账单及历史筛选已部署 | 见问题 1、2。补供应商回执、轮换一致性、真实跨时段定价和 AT-015 对照 | 无 |
| [M1-07 整场总结](M1-07.md) · 2 | 逐字稿 PT-010、分章续算、封存及覆盖证据已有实现 | 见问题 6～8、11。补新场长文多层归并、主题与报告独立性、迟到修订、人工版本保护及回放 | M1-04 |
| [M1-08 任务详情](M1-08.md) · 1 | P0～P2 诊断、账单、关系和时间线已有部署及部分真样本 | 见问题 1、2、11。直接依赖、等待授权、重试后成功、历史缺失需真实样本 | 无 |
| [M1-09 通知](M1-09.md) · 1 | 巡检和聚合已运行，费用通知有真实证据 | 见问题 1～10。真实登录双标签、自然故障及恢复留史待补，站外送达不在本轮 | M1-02、03、04、06、07、08 |

项数按各任务在 backlog 内的引用计，AT-005、UI-038 等有交叉，不累加为完成率。所有七项离线工作均可继续。M1-05 仍需 M1-02 通过。M2-01 可以准备离线工作，优先级低于当前直播风险。

## 费用核查与风险排序

截至 17:27 的快照有 9,350 笔已结算、29 笔已释放、1 笔未知。每笔已结算预留关联一条流水。只取标记为真实支出的 9,344 条，其中 9,295 条为 reported、49 条为 reconciled。以供应商和非空请求号分组，未找到跨预留重复请求号。该检查无法排除不同请求号的重复业务调用，或无请求号记录的供应商侧差异。

12 月 24 日 02:50 后，按登记的 Flash 模型排除提示词测试，636 条真实流水有时段和缓存归类，低峰 543、高峰 93，均未超过对应预留。此为本地账本核对，未证明供应商实扣金额或跨边界规则。唯一未知任务 `74fbaa62…` 对应预留 `b97e3407…`，12 月 23 日 22:31:19，CNY 0.08922，无流水。按任务和预留分别调用只读账单查询，均恰好命中这一条。通知仍未解除。

17:38:43 复查正式库，这条通知的已读时间为 17:27:25，版本 2，发生次数 1，证据 1 条，创建和更新事件各 1 条。未读数已变为 0，未解除仍为 1，预留仍为 unknown。这为“已读、解除和销账分离”提供了实际证据。本轮审计没有修改已读状态，未核实操作来源、页面渲染或跨标签同步。部署后仍无新增实播。

下面的 P0 表示优先修复或验证，不代表正式环境已发生对应事故。每项列出触发条件和下一轮通过标准。

### 优先处理

| 编号和证据 | 触发、影响与代码 | 修复后应满足 |
|---|---|---|
| 1 · P0 正式库已证实 | [人工核账](../../backend/src/finintel/live_reconcile.py#L171) 把上限按 reconciled 记入，[任务费用](../../backend/src/finintel/runtime/task_context.py#L847) 仅以 estimated 标记估算。49 笔均为人工核账，无供应商请求号，金额等于预留上限，合计 CNY 0.68233080。正式只读 read_task_bills 返回 49 个任务，带估算标记的为 0。[服务账单](../../backend/src/finintel/ai/service_admin.py#L93) 也未返回逐笔来源。 | 任务、调用、场景和账单统一标明人工上限等来源。混合账单保留分项、币种和未知状态，不变更历史金额。 |
| 2 · P1 合成复现 | [计费巡检](../../backend/src/finintel/notice_pipeline.py#L45) 对同任务两笔 unknown 产生两个键，给页面的目标却只有一个。[通知跳转](../../apps/web/src/pages/NotificationsPage.tsx#L82) 按任务过滤，[任务处理建议](../../apps/web/src/pages/TaskDetails.tsx#L113) 仅打开费用首页。 | 两条通知分别定位两笔预留，已隐藏业务仍可核对授权账务。另验只挂 ToolCall 的预留，现场尚无此样本。 |
| 3 · P0 合成复现 | [首次登记缺失](../../backend/src/finintel/notice_live.py#L432) 且无历史观察，返回空信号，启用账号查询次数为 0。其他阶段正常且无异常时可能显示业务正常。 | 区分没有启用监控和有监控但未登记，后者不得报正常。 |
| 4 · P1 合成复现 | [抖音验证](../../backend/src/finintel/notice_live.py#L108) 交接 checking 120 秒后，分别输入 EXPIRED、UNREADABLE，均只显示“正在复核抖音验证结果”。 | 明确授权无效优先显示，同绑定恢复才解除，保留交接历史。 |
| 5 · P0 合成复现 | [同场录制判断](../../backend/src/finintel/notice_live.py#L282) 在两平台均出现相同路径。第 0 秒报停滞，第 10 秒换成租约有效但没有媒体的新运行，第 10、65 秒均无异常，第 70 秒才报缺媒体。[同步逻辑](../../backend/src/finintel/notices.py#L206) 会把原提醒解除。 | 换代只更换运行与租约证据，未收新媒体前保留同场中断。手停、下播、换绑另记退出原因。 |
| 6 · P0 合成复现 | [音频恢复](../../backend/src/finintel/recording/recovery.py#L79) 连续三次在建单前抛出文件缺失，均被记录后正常返回。[账号扫描](../../backend/src/finintel/live_maintenance.py#L152) 登记了 ASR 成功，缺单候选仍为 0，后续收尾可能一直等待。 | 对确认仍在处理范围且需要音频的运行，清单读取失败持续出现时单独提示，修复并重新确认后解除。排除已删除目录，避免旧告警回流。 |
| 7 · P0 合成复现 | [扫描登记](../../backend/src/finintel/pipeline_observation.py#L142) 在新 Worker 未扫成功前采用新启动时间。[扫描检查](../../backend/src/finintel/notice_pipeline.py#L319) 输入同阶段、同周期、无成功记录，启动已 95 秒时报警，新代刚启动时无信号。 | 同一启用范围跨代延续最近成功时间或首次应扫描时间，直到实际扫描成功或明确停用。需加临时 PG 重启回归。 |
| 8 · P0 静态风险 | [执行检查](../../backend/src/finintel/notice_pipeline.py#L129) 依赖失租或截止时间。[执行器](../../backend/src/finintel/runtime/worker.py#L124) 可独立续租。按 [业务阶段](../../backend/src/finintel/task_stages.py#L63) 排除 155 条旧 PT-004 后，转写 4,812、校对 3,659、分段 838、主题 472、总结 664，共 10,445 行，截止时间均为空，抽查时在跑 0。仅续租而无业务推进的任务可能长期漏报。 | 用不返回且持续续租的合成处理器复核。按阶段区分进展、合法长调用和持续停滞，仅提醒，不自动重发。 |

### 处理入口与权限

| 编号和证据 | 触发、影响与代码 | 修复后应满足 |
|---|---|---|
| 9 · P1 合成复现 | [诊断面板](../../apps/web/src/pages/live/RecordingDiagnostics.tsx#L263) 在从未开录、无停录原因、无质量或回放证据时直接返回空。通知能进入直播页，找不到承诺的“录制诊断”对话框。 | 对应无运行分支提供“尚未创建录制”的事实、最近有效监控证据和安全导航，不构造停录原因。 |
| 10 · P0 合成复现 | [通知列表](../../apps/web/src/pages/NotificationsPage.tsx#L334) 首次 200、刷新 403，拒绝提示出现后旧标题按钮仍在。详情与直播详情也需检查同类缓存。当前仅证实前端合成场景，不代表服务器允许越权读取。 | 收到明确无权限响应后隐藏旧列表、详情、来源和操作。保留 503 断网时的提示及重试能力，复查跨页、双标签。 |
| 11 · P1 静态风险 | [总结进度](../../backend/src/finintel/timeline/progress.py#L150) 选择最新任务并填入编号，[工作台](../../apps/web/src/pages/live/LiveProcessing.tsx#L139) 据此提供跳转。[任务读取](../../backend/src/finintel/runtime/service.py#L544) 另做可见性过滤，已结清且被隐藏的终态任务可能出现无效入口。 | 在临时库构建可见直播与已隐藏总结任务，分别验证进度事实和链接权限，验证被隐藏对象不会暴露旧内容。 |

## 哪些记录需要更新

- 12 月 19 日的 [M1-02 验收矩阵](M1-02/completion-audit.md) 是当时基线。其后上线了采集恢复、退役保护、下播时钟与巡检，旧矩阵不代表新版通过，也不应据此认定这些代码未发布。
- [M1-06 历史进度](progress.yaml) 的 standard_billing_179 和 usage_history_182 保留当时未部署的记录。本次确认正式环境包含费用页与查询代码，按任务和预留分别验证了筛选。完整组合筛选、大账本性能及供应商实账仍未验收。
- [ADR-297](../adr/ADR-297.md) 的阅读与总结调度有部署记录，状态仍为待复核。先前用户批准的跨服务删除与接回方案已登记为 [ADR-298](../adr/ADR-298.md)，不据此改变另一项的审核状态。
- 未开发部分包括本轮发现的跨代恢复判据、人工估算来源透传、按预留精确导航及零运行诊断空态。它们和已有但未完成正式验收的能力分开登记。独立宿主机探测、站外推送、M5-02 全量容灾回归不属于本轮。

## 本次验证和复现

常规命令均退出 0。除专门的只读核验外，回归使用本地替身和合成数据，不触发平台或真实模型请求。

```sh
backend/.venv/bin/python scripts/check_live_recovery.py
backend/.venv/bin/python scripts/check_live_consistency.py --revision 4e00d91e
(
  cd backend && .venv/bin/python -B -m pytest -q --tb=short -p no:cacheprovider tests/test_auto_capture.py tests/test_live_health.py tests/test_live_reconcile.py \
    tests/test_live_maintenance.py tests/test_live_policy.py tests/test_task_context.py \
    tests/test_task_trace_projection.py tests/test_task_stages.py tests/test_notice_live.py tests/test_notice_contract.py \
    tests/test_pipeline_observation.py tests/test_live_closeout_unit.py tests/test_real_correction.py \
    tests/test_pro_loaded_marker.py tests/test_deepseek_pricing.py tests/test_scene_routing.py \
    tests/test_summary_leaf_budget.py tests/test_live_window_summary.py
)
(
  cd apps/web && pnpm exec vitest run --maxWorkers=1 src/pages/NotificationsPage.test.tsx \
    src/pages/TaskTrace.test.tsx src/pages/TasksPage.test.tsx src/pages/live/SummaryStatus.test.tsx \
    src/pages/settings/ExternalServicesPage.test.tsx src/pages/LivePage.test.tsx
)
```

- 后端 18 个文件 294 项，Web 6 个文件 156 项。测试环境有 HTMLMediaElement.load 未实现提示，不据此判定实际媒体播放通过。既有一致性脚本只核对选定模块，另核对全部受版本控制的后端 Python 文件与实际 Web 源文件和资源，检查前后目标容器未变。
- 后端额外探针在干净归档用合成 Watch、RecordingRun、有效租约、AsyncMock 和可控时间运行，退出 0 表示成功观测到表中的行为。问题 6 模拟 dispatch_audio 连续三次抛 FileNotFoundError。问题 7 向 _scanner_signals 先后提供两代登记，均为空扫描历史。没有重启正式 Worker。
- 前端在单独的 Git 归档中复用 [NotificationsPage.test.tsx](../../apps/web/src/pages/NotificationsPage.test.tsx#L284)。问题 9 去掉 NOT_RECORDED 样本的人造 NETWORK 停录原因。问题 10 使用 MSW 先返回一条通知，再对列表返回 403，点击刷新，等待拒绝提示的 title 可见并断言旧标题不存在。运行 `pnpm exec vitest run --maxWorkers=1 src/pages/NotificationsPage.test.tsx --testTimeout=12000 -t '从 RECORDING_MISSING|已加载列表刷新'`，退出 1，2 项失败，7 项未选。两项分别失败于找不到对话框、旧按钮仍在。没有把失败用例或跳过项计入 156 项通过。
- 正式核验只读查询任务、预留、流水、监控与巡检时间，并通过正式库只读事务复用 read_task_bills、usage_page。实际客户端登录、故障注入、整库还原、供应商回执、主动重试和本轮新增实播均未执行。此次无数据库迁移，无需服务回滚。

## 下一步与验收顺序

1. 先用临时库验证问题 8、11 和跨代扫描，按 [ADR-302](../adr/ADR-302.md) 审核范围补齐以上反例与正常对照。处理未知费用时单独核对供应商回执，不按人工上限自动销账。
2. 首个可用的真实登录会话仅做只读验收，核对未读、异常、来源与待核账单。走读不改变已读状态。用受控测试会话另验权限、并发和历史恢复。
3. 两个平台独立取自然场次，记录发现、首份媒体、收件连续性、封存及登记、实际五阶段、冻结版本、引用和费用。开播时间未知时只报告检测到首包耗时。按连续场次及并发要求补充证据，首场成功不自动关闭全部验收项。
