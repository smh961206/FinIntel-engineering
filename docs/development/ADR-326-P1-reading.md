# ADR-326 第三批直播详情与阅读

2026-12-29，M1-11、UI-042。沿用[原需求](../product/simplification.md)、[直播阅读](../design/ui-ux/live.md)与[录制诊断](../design/ui-ux/monitoring.md)。基线 `db703be2`，仅改 Web。无接口、数据库、任务语义、录制器或供应商变更。

| 编号 | 复验及交付 |
| --- | --- |
| P1-13 | 诊断、进度和编号快捷复制保留。停录和删除收进更多操作。复用原受阻说明、二次确认和对象校验。 |
| P1-14 | 沿用采样、租约、最近收件、同场回放索引和缺口证据。回放信息移至诊断首屏，索引不能证明整场完整。 |
| P1-15 | 核验结论、时长、缺失影响与缺口定位优先。按需展开运行与重连，文件、核验与逐次轮询沿用原入口。 |
| P1-16 | 复用正文拼接和手动复制。显示复制范围和成功反馈，读取失败不称整场。 |
| P1-17 | 复用单页补载、输入法保护和暂停继续。补齐完成范围，未查完不报无匹配。 |
| P1-18 | 复用场次、内容和任务核对。展示可读稿版本，有独立新任务证据才标明旧稿，模拟稿不作交付证明。 |

## 回归

- 改前 353 项通过。改后 `pnpm exec vitest run --maxWorkers=1 LivePage.test LiveWorkbench.transcript LiveWorkbench.editions LiveWorkbench.test LiveSummary.test ReadingIndicators ReadingItems SummaryStatus RecordingNotice sessionPresentation recordingProcess DeleteRecord LiveWorkbench.readingScope CopyValue ReadingNavigation DiagnosticGaps SummaryState readingStatus` 实际命中 11 文件 364 项，通过。折叠后曾隐藏恢复收件状态，已对正常收件、停滞、失租、恢复和刷新失败核对首屏显示。模拟 DOM 无媒体播放能力。
- `pnpm --dir apps/web build`、变更范围 Prettier、ESLint、Ruff 通过。保留 HLS 大包警告。
- 真实停录、删除、重处理及模拟故障不在上线操作范围。回退仅在重新取得发布锁、复查 Web 保护和实际版本后单独恢复旧静态目录。
- Chrome 隔离合成验收 `test_live_ai_browser.py` 覆盖 1440、768、390、320 和 1190 深色布局，`test_summary_brief_browser.py apps/web/dist` 覆盖 390、1440 的诊断折叠、异常筛选、文件核验与正式稿替换，退出码均为 0。设计静态检查、ADR 关系和文档测试 23 项通过。

## 本机发布与实测

北京时间 2026-12-29 00:16，代码 `24d6b168`，合入 `472e49d8`。合并后 Web 树一致，隔离快照再次通过 364 项 Vitest 和 23 项文档测试。真实部署目录含运行凭据，静态设计检查只使用不含运行目录的 Git 快照。

- 发布锁内按主线 `check_live_recovery.py --service web` 在准备、切换前后均未检测到受保护对象。仅以 `--no-deps` 替换 Web，`fb36a596a001` → `3bbb860072a8`。其他 8 个实例保持不变，录制器 `fa247c6952c8` 启动时间、挂载和重启计数 0 不变。API、数据库健康，容器 1048 份文件核对一致，HTTP 验证本次构建 49 个资源和 8 个页面路径。运行证据位于本机 `data/releases/reading-p13-24d6b168-5ZZSAKae/web.verified.json`。旧包 `replay-3879513e-MUx3Rh` 保留。
- 隔离 Chrome 登录本机，已结束场次 `43c0548f`、`697109fc`、`832deed5` 分别以 1440、390、320 像素复验。更多操作可关闭、无停录入口，诊断时长、运行折叠、异常筛选、核验页和总结正文及版本可读。三场均显示已加载逐字稿范围，搜索可暂停、继续、完成、清空，暂停时不误报无匹配，页面和页头未横向溢出。无页面错误、API 错误或业务写入。
- 复制使用页面内替身接收真实正文，首场注入剪贴板拒绝并核对手动复制长度。未改系统剪贴板。停录、删除、旧稿与新任务并存、故障分支为模拟回归。未验证真实直播中切换、真机或新一次供应商调用。M1-11 整体保持进行中，下一项 P1-19 随 M1-10 复验跨页返回。

## 12 月 29 日午间界面修订

按 [ADR-326](../adr/ADR-326.md) 更新上文 P1-16、18 及[前批 P1-12](ADR-326-P1.md)，代码 `4eaf3180`。范围为 M1-01、04、11，关联 UI-007、UI-038、UI-042。

- 开启后台播放时跳到任务列表，旧直播页面仍挂载，原弹窗通过 Portal 留在页面顶层。新增回归在改前检出打开的遮罩。改后后台播放、画中画共用前台判断，页头操作和独立总结重做入口随页面退出前台，停止请求额外进度。返回原场复用视频和已保存的进度位置。检查阶段、统计、全部任务及重做回执的跳转路径。展开明细仍在原弹窗内。
- 三个阅读搜索栏统一使用单个复制图标，保留实际复制范围、稿件版本提示、成功反馈和拒绝剪贴板后的手动复制。总览与直播中心共用场次行，去除所有 AI 分项、延迟、旧接口提示及总结标记，保留录制异常和详情诊断。总览页头说明和按钮同排，窄屏换行。监控卡片移除在播直达及额外查询，总览仍独立核对活动场次。
- 博主列表与账号卡片共享本机监控查询。按档案、平台、账号及开启和绑定状态判断，刷新失败撤下标记。初次测试发现切换到详情时新挂载的观察者未采用仍有效的查询缓存，已修复并补测，无额外平台访问。

### 验证与发布

以下最终检查退出码均为 0。Web 在独立目录构建，首次缺少仓库外层类型文件，补齐同一基线的交接脚本、类型声明和设计令牌后通过。发布前按提交树逐文件核对构建输入。

- 在 `apps/web` 执行 `pnpm exec vitest run --maxWorkers=2 src/App.test.tsx src/pages/{LivePage,OverviewPage,CreatorsPage,CreatorMonitoringState}.test.tsx src/pages/taskNoticeReturn.test.tsx src/pages/live/{LiveWorkbench.*,LiveWorkbench,LiveProcessing.partial,ReadingIndicators,LiveSummary,ProgressPanel,workspacePlayback,RecordingNotice}.test.tsx src/test/{webCurrent,experience}.test.ts`，22 文件 588 项通过。变更范围 ESLint、Prettier、Ruff 检查、`pnpm build` 通过。保留 jsdom 媒体方法未实现与 HLS 分块提示。
- 指定候选 `FININTEL_UI_BUNDLE`，用 `backend/.venv/bin/python -B` 分别运行 `apps/web/scripts/test_live_ai_browser.py` 和 `apps/web/scripts/test_processing_browser.py`，隔离 Chrome 合成数据，1440、768、390、320 和 1190 深色各通过。覆盖总览对齐、卡片、在播来源、列表、复制与任务往返。后台保留原视频节点的跳转为模拟 DOM 回归。未做真实账号登录、真机、系统画中画或实播播放连续性验收。
- 北京时间 12:12:59 本机 finintel-demo 仅切换 Web，`3bbb860072a8` → `673f1f23f7b8`。持锁准备、切换前后按 `backend/.venv/bin/python -B scripts/check_live_recovery.py --service web` 复查，李大霄抖音直播会话、监控、录制和租约均受保护。使用 `--no-deps --no-build --pull never`，录制器 `b1ca993261f4` 启动时间、挂载和重启次数 0 不变，其余八个非 Web 实例均未变化。核对容器 1105 文件、HTTP 49 份资源与 8 个页面路径、健康及数据库。证据见本机 `data/releases/live-ui-4eaf3180-4FsemS/web.verified.json`。无迁移，回退需重新持锁核对实例与保护后只恢复旧 Web 只读挂载，未执行回退。后续可按 UI-042 核对真机和实播期间跨页返回。

## 2026-12-29 总览和录制诊断补充修订

M1-11、UI-042、P1-12、P1-15，提交 `2055b35e`。按后续标注更新前述展示规则。总览原先用开播提示替代导航副标题，删除公共页头仅此一处使用的同排模式。恢复固定副标题，从在播行打开场次，未关联时仍可定位监控账号。保留未知状态与读取失败的检查入口。录制诊断去掉包住时间线与各环节状态的折叠控件，保留逐次轮询、单次异常和文件明细各自的展开操作。检查了共享页头、在播行、诊断入口及浏览器脚本。AI 当前任务和累计执行的统计未调整。

- 原实现缺少副标题，录制诊断两例需手动展开。修订后在 `apps/web` 执行 `pnpm exec vitest run --maxWorkers=2 src/pages/OverviewPage.test.tsx src/App.test.tsx src/test/webCurrent.test.ts src/test/experience.test.ts RecordingNotice recordingProcess ProgressPanel`，6 文件 147 项通过。修正监控提示数字拼接的 ESLint 报错后，变更范围 ESLint、Prettier、Ruff、独立目录 `pnpm build` 和 `backend/.venv/bin/python -B -m pytest -q scripts/test_task_context.py scripts/test_ui_docs.py scripts/test_adr_relations.py` 23 项通过。保留模拟 DOM 媒体方法和 HLS 分块提示。
- 最终构建使用 `FININTEL_UI_BUNDLE` 运行 `apps/web/scripts/test_live_ai_browser.py`，1440、768、390、320、1190 深色通过。以同一构建目录为参数运行 `apps/web/scripts/test_summary_brief_browser.py`，390 和 1440 通过。以上最终命令退出码均为 0。隔离 Chrome 使用合成数据。下一项为 UI-042 真机及实播交互复验，本轮未登录真实账号。
- 北京时间 12:22:48，持发布锁按 `backend/.venv/bin/python -B scripts/check_live_recovery.py --service web` 准备并在切换前后复查。李大霄抖音直播会话、监控、录制运行、租约受保护。仅以 `--no-deps --no-build --pull never` 切换 Web，`673f1f23f7b8` → `41419876d413`。录制器 `b1ca993261f4` 启动时间、挂载及重启次数 0 不变，八个非 Web 实例均未变化。1148 个容器文件、49 份 HTTP 资源、8 个页面路径、服务及数据库健康检查通过。见本机 `data/releases/overview-2055b35e-eDVHZG/web.verified.json`。无迁移。回退需重新持锁复核门禁及实例，仅恢复上版 Web 只读挂载。

## 2026-12-29 核验详情与 AI 历史展示

M1-11，UI-042、ADR-320。按用户补充要求仅修改两个弹窗的展示和回归，不扩展 AI 处理能力。代码 `e694d796`。

- 核验原先将录像、音频分成两张通栏卡，时长说明没有下内边距。统一内边距和时长排列，宽屏并排、窄屏顺排。核验结论独立于临时分片复核，未登记音频不推断为漏录。保留长区间、缺口定位、诊断复制和零值与未知的区别。
- 本场历史按钮固定输出摘要，展开时明细再次输出同一统计。现在摘要只在收起时显示，展开后分组查看执行次数与任务项数，主动展开才滚到明细。逐阶段统计与本场统计范围不同，保留各自的筛选。未更改计算、后端、费用、接口或数据库。
- 修改前 3 个回归断言失败。改后在 `apps/web` 运行 `pnpm exec vitest run --maxWorkers=2 src/pages/live/RecordingNotice.test.tsx src/pages/live/ProgressPanel.test.tsx src/pages/LivePage.test.tsx src/pages/live/LiveProcessing.partial.test.tsx src/test/experience.test.ts src/test/webCurrent.test.ts`，6 文件 209 项通过。覆盖 374 项当前任务、376 次累计执行、2 项已替代、重试与恢复、刷新及复制。调整滚动后移除 ESLint 报出的多余可选链。变更范围 ESLint、Prettier、Ruff、独立目录 `pnpm build` 及 `backend/.venv/bin/python -B -m pytest -q scripts/test_task_context.py scripts/test_ui_docs.py scripts/test_adr_relations.py` 23 项通过。保留 jsdom 媒体方法和 HLS 分块提示。
- 隔离 Chrome 以最终构建为参数运行 `apps/web/scripts/test_summary_brief_browser.py`，390、1440 核对双栏、单栏、长区间和键盘切换。以 `FININTEL_UI_BUNDLE` 指向同一构建运行 `apps/web/scripts/test_processing_browser.py`，1440、768、390、320 及 1190 深色核对历史展开、收起、可见范围和任务往返。最终命令退出码均为 0。均为合成数据，下一项是真机与实播交互复验。
- 北京时间 12:33:19 本机 finintel-demo 独立切换 Web，`41419876d413` → `328ca248b2b6`。持锁准备及切换前后用 `backend/.venv/bin/python -B scripts/check_live_recovery.py --service web` 复查。李大霄抖音直播会话、监控、录制运行和租约受保护。仅更新 Web，使用 `--no-deps --no-build --pull never`。其余八个实例未变，录制器 `b1ca993261f4` 启动时间、挂载及重启次数 0 不变。1191 个文件、49 份 HTTP 资源、8 个页面路径、服务和数据库健康核对通过。见本机 `data/releases/verification-e694d796-MdNzTpGO/web.verified.json`。无迁移，回退需重新持锁复查保护与实例后按同目录 `web.rollback.json` 恢复旧 Web 只读挂载。
