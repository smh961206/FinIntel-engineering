# M1-04 直播阅读页签状态

## 2026-12-29 统一三个页签的占位和操作

M1-11、UI-042。按用户确认，将同日的空态规则扩展到各处理阶段，现行样式见[直播阅读规范](../../design/ui-ux/live.md#阅读页签与检索)。任务失败、等待、排队、处理中、待核对、取消和暂无内容共用浅灰插图、正文色标题及无图标操作。首次读取失败、总结无可读正文及场次不匹配也覆盖。保留页签颜色、错误原因、等待时长、已读正文和资源重试。录制诊断、证据缺口及校对差异不属于占位提示。未改变任务、预算和发布判定。

- 最初浏览器验证发现仅有取消任务、尚无汇总和正文时，总结回退至「暂无」。已显示取消及任务链接。新增测试对调度等待的任务范围最初期望错误，核实后按本场全部任务断言。音频核验与调度都按本场查看，分章与排队按总结类型筛选。保留并行提交 `74e7f36d` 对已有正文的简化。
- 在 apps/web 运行 `node node_modules/vitest/vitest.mjs run --maxWorkers=1 src/pages/live/{ReadingIndicators,SummaryStatus,LiveSummary,LiveWorkbench,LiveWorkbench.editions,LiveWorkbench.readingScope}.test.tsx src/pages/LivePage.test.tsx`，7 文件 272 项通过。Vite 临时构建、`pnpm typecheck`、`pnpm docs:sync`、`pnpm docs:check` 退出 0，生成清单无差异。后端 `.venv/bin/python -B -m pytest -q tests/test_web_current.py ../scripts/test_task_context.py` 16 项通过。
- 本机临时目录 `/private/tmp/fi-read-style.3lYGhP` 的 `verify.py` 仅用合成数据和隔离 Chrome。检查 320、390、1440 像素宽度的浅深主题。每组覆盖四张反馈图的总结阶段，以及三个页签各自的等待、运行、失败、待对账、取消、暂无和读取失败，共 150 个画面。检查插图和操作、标题、动画及溢出，退出 0。
- 改动文件 ESLint 与 Prettier 通过。隔离快照设计检查通过。沿用下方整站回归未完成记录，本轮只计阅读区定向通过和本机 Web 发布。自然实播与移动真机待验。

### 本机 Web 发布

2026-12-29 北京时间 22:01:58，finintel-demo 的 Web 从 `6e44e86f` 切换到 `e758a521`，包含空态插图与 `74e7f36d` 的正文提示精简。首次切换前发现主线变化，检查停止，未操作实例。确认 `26557782` 只新增文档改动，Web 目录树相同。发布包由 Git 快照重建，51 个非映射文件与上述 Chrome 验收包逐字节一致。

- 在本机发布锁内执行 `backend/.venv/bin/python -B scripts/check_live_recovery.py --service web`，22:01:06、22:01:45、22:01:54、22:02:09 均无受保护对象。核对原包 1944 文件、实例、镜像、网络、端口、挂载、配置与回退包。通过 `up -d --no-deps --no-build --pull never --wait --wait-timeout 95 web` 仅更新 Web 静态目录只读挂载，保留已有资源。
- 新实例 `82f40402b8b2` 的 1990 个文件核对通过，HTTP 校验 51 个运行文件与 10 条路由，Web、API、数据库健康，其他八实例不变。录制器 `a28314ac2600` 启动时间为北京时间 14:24:03，重启 0 次，挂载不变。未操作 Worker、录制器或数据库。未使用真实账号触发任务。
- 证据在本机 `data/releases/reading-e758a521-3lYGhP/web.verified.json`。无迁移。回退前重新持锁核对门禁、实际版本与回退清单，使用同目录 `web.rollback.json` 仅恢复上一版 Web 挂载。

## 2026-12-29 移除正文上方的任务提示条

M1-11、UI-042，见 [ADR-317](../../adr/ADR-317.md)。总结、时间轴、逐字稿共用的任务提示和「查看任务」已从搜索框上方移除，逐字稿不再单列校对范围。保留页签状态、空态操作、读取失败重试和页头进度入口。仅有校对版本的文字可供搜索和复制。

- 基于 `6e44e86f` 单独提取本轮改动验证。首次新增总结断言时默认仍选中逐字稿，改为先点击总结。Web 目录执行 `pnpm exec vitest run --maxWorkers=1 src/pages/live/{ReadingIndicators,LiveWorkbench,LiveWorkbench.editions,SummaryStatus,LiveWorkbench.readingScope,LiveSummary}.test.tsx`，143 项通过。改动文件 ESLint、Prettier、`pnpm typecheck` 和 Vite 临时包构建退出 0，仍有分块超过 500 kB 的提示。
- 临时脚本 `/private/tmp/fi-reading.y8xTBi/src/apps/web/scripts/check_reading.py` 使用隔离 Chrome 和模拟响应。320、390、1440 像素宽度下，三个页签搜索框均可点击聚焦，与页签栏相距 13 像素，无额外提示条、任务链接或横向溢出。未部署，未验自然直播或移动真机。无需迁移，回退 Web 展示即可。

## 2026-12-29 恢复三个页签的空态插图

M1-11、UI-042。按用户确认更新 12 月 28 日的空态规则。此前共用组件排除了中性状态，单独解除该限制后，390 × 844 模拟直播的阅读区只有 195px 高，仍会命中旧的 14rem 隐藏条件。现按[阅读规范](../../design/ui-ux/live.md#阅读页签与检索)复用时间节点、声波和文档插图，暂无内容时用浅灰色，空间较小时缩小。等待、运行、异常、加载、正文和任务路由不变。

- `node node_modules/vitest/vitest.mjs run --maxWorkers=1 src/pages/live/{ReadingIndicators,SummaryStatus}.test.tsx` 定向运行 53 项通过。覆盖没有可用逐字稿、首段校对、等待、失败和切回正文。Vite 构建、ESLint、类型、改动文件 Prettier 与 Ruff 检查通过。清单同步无差异，Web 文档检查 8 项、后端清单及任务检查 16 项通过。
- 最终临时包使用隔离 Chrome 和模拟响应。320、390、820、1440 宽的浅深色共 22 个画面通过，390 模拟在播 37 秒的时间轴、逐字稿，其余宽度检查全部三个页签。核对图形在标题上方、无持续动画、无横向溢出。140px 高度下收起插图，标题仍可见。另用 `test_live_lookup.verify(empty_documents=True)` 在 390、1440 宽核对键盘切换及插图可见，退出 0。
- 全量 Vitest 在费用及任务筛选出现 5 项失败，另有 34 项跳过。录制期间负载高，停止本轮全量单测和首次构建的整站浏览器回归，分别退出 130、143，后者已通过 5 组。最终版仅计定向验收。临时脚本和日志位于本机 `/private/tmp/fi-placeholder.fWzM2C`。未部署、未验自然实播或真机。无迁移，回退只需恢复组件及对应测试和说明。

## 2026-12-28 历史记录

2026-12-28，UI-005、UI-013。本机 Web 最新版已完成五场真实回放和模拟状态复验，见[三页签状态与首段校对上线](#三页签状态与首段校对上线)。移动真机及在播首段自然到达仍待验。

## 本轮调整

总结把标题、徽标、说明和旋转图标叠在一起，时间轴和逐字稿另有一套重复提示。三者现在共用 [ReadingPlaceholder](../../../apps/web/src/pages/live/ReadingPlaceholder.tsx)，沿用现有 Button、Lucide 和主题变量。页签承担运行反馈，正文用静态插图和一句具体进展。阅读区低于 14rem 时收起插图。等待时长、失败建议和当前可用操作独立显示。切换状态不重建相同的任务入口。已有正文、首次读取骨架和读取失败重试沿用原路径。

核对 [进度投影](../../../backend/src/finintel/timeline/progress.py)发现发布版本不可读与未形成逐字稿共用 UNAVAILABLE。总结保留服务端具体原因，页签与阶段提示在无任务编号且已知转写覆盖为零时才标无可用逐字稿。时间轴和逐字稿还要核实当前没有文字。覆盖未知不推断为零。已发布但未读到正文时继续待核对。

## 离线证据

以下最终命令均退出 0。Web 命令在 apps/web 目录执行，浏览器用隔离临时目录、Chrome 自身沙箱和合成录像，所有网络请求均由测试夹具处理。

- `pnpm exec vitest run --maxWorkers=1 src/pages/live/{SummaryStatus,LiveWorkbench,ReadingIndicators,LiveProcessing.partial,ProgressPanel,LiveWorkbench.transcript}.test.tsx src/pages/LivePage.test.tsx` 共 254 项。覆盖八种总结状态、等待切换时的焦点、键盘切换、错误与恢复、空稿、按场次筛选和正文替换。初测补齐已下播样本的离线状态，按当前页签查询同名入口。并发回归一次失权用例超时，保留原断言和超时设置，单进程调度全组复测通过。
- `pnpm typecheck`、改动文件 ESLint 与 Prettier、`pnpm exec vite build --outDir <临时目录>` 通过。构建仍提示部分分块超过 500 kB。jsdom 无完整媒体播放能力，播放另用 Chrome 核查。
- 仓库根目录运行 `backend/.venv/bin/python -B apps/web/scripts/test_summary_brief_browser.py <构建目录>`，390、1440 宽度的三页签任务链接、正文无重复动效、减少动效、正式稿替换通过。脚本 Ruff 检查与格式通过。另用临时夹具检查 320、390、820、1440 宽度，含深色、键盘及 179 像素高的阅读区。320 和 1440 各覆盖全部八种总结状态，样本没有横向溢出或操作裁切。
- `pnpm docs:sync` 无清单差异，`pnpm docs:check` 8 项通过。backend 目录 `.venv/bin/python -m pytest -q tests/test_web_current.py ../scripts/test_task_context.py` 16 项通过。

## 本机发布

2026-12-28 北京时间 21:23:22，主线 `7444f105` 独立发布到 `finintel-demo`。从 Git 快照构建，非映射文件与浏览器测试用包逐一相符。保留旧版静态资源，未打包其他工作区修改。未改动接口、数据库、任务或费用。

- 在发布锁内用当前主线 `backend/.venv/bin/python -B scripts/check_live_recovery.py --service web` 逐次检查。预检、准备、切换前后均无受保护对象。原 Web `6621f2b8381b` 的 483 个文件符合清单。冻结现有配置，仅变更 Web 只读静态挂载，执行 Compose `up -d --no-deps --no-build --pull never --wait --wait-timeout 95 web`。
- Web `11de33949d7a` 的 526 个文件符合清单。HTTP 核对 49 个本版非映射文件、10 条路由、Web 健康及 API 数据库健康通过。9 个常驻实例健康，其余 8 个实例不变。录制器 `c7d3e4003078` 的启动时间 16:38:52、重启次数 0、挂载和网络均未变。
- 隔离 Chrome 在 390、1440 宽度直接从本机 Web 加载 HTML、脚本和样式，业务请求与媒体仍使用合成夹具。三页签状态、任务链接、减少动效和正式稿替换通过，退出 0。未使用真实登录场次或移动真机。
- 本机证据目录 `data/releases/reading-7444f105-wN7RpXGi/` 保留 preflight、manifest、web.verified、verified 及回退清单。无需迁移。若需回退，重新持锁并复查最新实例、门禁和旧包摘要，只对 Web 使用 `web.rollback.json` 指向的上个挂载，避免覆盖后续发布。

## 真实回放复查与三页签修订

2026-12-28，M1-04 与 M1-11，UI-005、UI-006、UI-008、UI-042、AT-005。沿用已有阅读投影、检索、播放器高度测量及 Tailwind 样式，无新依赖。旧版将页签吸顶偏移与固定最小高度叠加，320 × 640 的搜索框被盖住 26 像素。逐字稿最小高度超过可用空间，320 与 820 下分页行与正文重叠。

- 单栏常规画面按工作区剩余高度限制高度，正文可滚动，分页独占一行。工作区以博主和时间区分同名场次，详情标题和状态允许换行。
- 三页签共用命中样式、空结果提示与导航。逐字稿未查完只报已找到数量。两个可回放页签共用时间链接，保留估算标记，段头移除无身份信息的图标和标签。
- 同名时间轴主题按时间和来源分别保留。精简为空时只恢复明确的过渡语，普通寒暄仍按原规则清理。总结按共同引用和分句比较收起重复表述。仅做有限的文字规则匹配，不承诺识别全部同义改写，原报告及任务版本未改。
- 隔离 Chrome 仅从本机入口读取真实业务和回放数据，候选静态资源来自独立工作树。12 月 24 日 18:56、27 日 10:54、28 日 12:29 和 19:41 均为已结束抖音直播。1440、390 宽度逐场检查三个页签。晚场另测 320、820 宽度。共 49 次阅读和检索采样，无横向溢出或页面脚本异常。搜索「的」命中 17、81、288 处，空结果仅一条提示，Esc 清空。在 320 × 640、390 × 844、820 × 920 触屏视口滚至底部，九个搜索框中心均可点击，三次点分页均由 29 增至 61 段。
- Web 目录用 Node 22 运行 Vitest 单进程，范围为 src/pages/live、LivePage、App、stickyOffset 和详情标题，35 文件 774 项通过。首次测试发现普通寒暄被恢复，收窄到过渡语后原断言通过。仓库根目录用 backend/.venv/bin/python -B 运行 apps/web/scripts/test_summary_brief_browser.py 和候选包，覆盖模拟读取、等待、处理中、正式稿替换、减少动效及窄屏命中。初版夹具重复返回首屏游标，补齐独立次页后复测通过。后端目录 pytest -q tests/test_web_current.py ../scripts/test_task_context.py 通过 16 项。
- 未触发重新生成、费用或外部平台访问。进行中、当前失败、等待、对账、取消、无正文没有对应真实场次。移动真机、其他博主、B 站和自然开播待验。无迁移，回退范围仅 Web。

## 2026-12-28 22:00 Web 发布

- 代码 `72a63dae` 已推送 master。首次切换检查发现主线前进，在变更运行实例前退出。核对 `5c92bb12` 仅追加后端及相关决策，两个提交的 apps/web 子树均为 `dad71464`。按新主线重新持锁、重新预检，构建范围不含并行任务的后端改动。
- Node 22 运行 TypeScript `tsc --noEmit`、改动文件 ESLint 和 Prettier、Vite 生产构建通过。Ruff 检查与格式通过。pnpm docs:sync 未产生清单差异，docs:check 8 项通过。pnpm 启动器曾提示 Node 26 与指定版本不符，最终检查直接用 Node 22.22.0。构建保留已有大分块提示。提交快照与实测包全部 49 个非映射文件逐一相同。
- 发布锁内逐次执行当前主线 `backend/.venv/bin/python -B scripts/check_live_recovery.py --service web`。预检、准备、切换前和复核均无受保护对象。旧 Web `1c5d9c1a7313` 对应 `1bbcf89b`，695 个文件与清单相符。保留旧静态资源，冻结配置和镜像，仅更新 Web 只读挂载。Compose `up -d --no-deps --no-build --pull never --wait --wait-timeout 95 web` 成功。
- 北京时间 22:00:06，Web `570b2d8b18af` 启动。738 个文件符合清单。HTTP 校验 49 个非映射文件、10 条路由、Web 和 API 数据库健康。9 个常驻服务健康，其他 8 个实例不变，录制器 `3b0c9f727f79` 的启动时间 21:48:18、重启次数 0、网络与挂载不变。
- 本机证据 `data/releases/reading-72a63dae-rlW6ReQ4/` 下保留 preflight、manifest、web.verified、verified 和回退清单。回退前须先持锁复核最新版本、门禁及旧包摘要，仅对 Web 使用 web.rollback.json 中的旧挂载。若有新发布则重新评估，不覆盖其他改动。
- 上线复验直接从本机 Web 加载页面和资源，入口摘要前缀 `4afb8f627629`。隔离 Chrome 重跑同一组 4 场 12 页签、49 次采样、9 次触屏搜索框命中、3 次触屏分页，退出 0。4 场首批 29、41、37、72 段均无通用说话人标签。三栏搜索框在 1440 宽度均为 578 像素。320 宽度逐字稿搜索 288 处时输入区由 53 增至 172 像素。12 月 28 日晚场相同观点只保留一次。12 月 24 日场 09:17、10:26 两个同名主题均能切换搜索命中，后一条显示过渡说明。未向仓库提交真实截图、会话或正文数据。

## 直播中首段校对前的展示

2026-12-28，M1-11、UI-042。此前检查使用空分片列表，遗漏了有转写原稿但没有可读校对稿的间隔。阅读区按原稿数量退出空态，正文却只接收校对稿，导致页签转圈且正文仅剩左上角的提示。时间轴、总结和选片对照已核对，选片对照保留逐片版本说明。

- 逐字稿正文与页签统一按可读校对稿判断。无正文时复用 ReadingPlaceholder，按任务进度与异常状态展示。没有明确任务时不推断正在校对。首段完成后显示正文，混合版本保留范围说明，搜索和复制不包含原稿。
- 22:17 只读查询用户反馈场次，首批 32 个分片中 6 个空文本，26 个非空分片有校对版本。此时仍在录制，校对阶段无未恢复失败。此快照不能倒推截图瞬间的任务状态。
- 原实现针对有原稿的等待、运行、失败新增 3 项测试，均复现缺少进度标题。修订后在 apps/web 运行 Vitest 单进程，ReadingIndicators、LiveWorkbench.editions、LiveWorkbench、LiveWorkbench.transcript、LiveProcessing.partial 及 LivePage 共 222 项通过。Vite 构建通过，保留已有大分块提示。隔离 Chrome 用本地候选包和模拟在播数据核对 1440、390 宽度，含上述三种状态和无明确任务，共 8 种组合通过。未部署，未改任务、录制或数据库，后续待验自然实播首段到达时的展示。
- 22:21 复查在用 Web 旧版本，本场校对有 3 项运行、0 项未恢复失败。22:21:17 实际逐字稿已显示 28 个段落，未出现旧提示。这是已有正文的实场观察，不作为新版首段前验收。TypeScript、改动文件 ESLint 及 Web 清单与交互规范测试 8 项通过。

## 三个页签的状态对照复核

2026-12-28，M1-11、UI-042，关联 UI-005、UI-013。本节记录发布前的本地候选版本，前文的部署和实场结论只对应当时的版本。

- 旧版把失败和提醒合并成橙色，等待与处理共用同一套叠纸插图。ReadingIndicators 与 ReadingPlaceholder 现共用状态颜色。文档、时间节点、声波分别表示总结、时间轴、逐字稿。等待使用琥珀色和虚线、空心或低幅形态，处理使用蓝色和实线、实心或高幅形态。失败的图标、插图和标题均为红色。只有页签带动效。空态保留必要的文字和操作，去掉正文插图。
- SummaryStatus 按等待原因精简标题，延迟时保留时长。页签提示与处理进度保留完整原因。对账提醒保留自动重发限制。任务先报错时正文跟随失败状态。缺稿提示仅在已知转写覆盖为零、无任务编号且状态为不可用时使用。已发布版本读取异常另行处理。
- 隔离 Chrome 在 1440 × 900 和 390 × 844 各检查三页签的等待、处理、失败、暂无内容、未形成可用逐字稿五种情况，另核对在播首段有原稿时的等待、处理、失败、无明确任务四种情况。共 38 张本地模拟截图。核对页签图标与正文插图颜色、失败标题、动效数量、按钮可见范围、首段任务链接和原稿隔离。新版未实场验收或真机验收。未切换 Web、录制器及其他服务，无迁移。回退只需还原本次 Web 改动。
- 合入导航改动后基于 `bc00628c` 工作区复测。apps/web 下 `node node_modules/vitest/vitest.mjs run --maxWorkers=1 src/pages/live/{ReadingIndicators,LiveWorkbench.editions,LiveWorkbench,LiveWorkbench.transcript,LiveProcessing.partial,SummaryStatus,ProgressPanel}.test.tsx src/pages/LivePage.test.tsx` 269 项通过。Vite 临时构建与仓库根目录 `backend/.venv/bin/python -B apps/web/scripts/test_summary_brief_browser.py <构建目录>` 两种宽度通过，包含减少动效、正式稿替换及任务链接。保留既有大分块警告。jsdom 不支持的媒体加载由 Chrome 合成回放补测。
- `tsc --noEmit`、变更文件 ESLint 和 Prettier、`pnpm --dir apps/web docs:sync`、`pnpm --dir apps/web docs:check` 以及 backend 下 `.venv/bin/python -B -m pytest -q tests/test_web_current.py ../scripts/test_task_context.py` 均退出 0，清单无差异，Web 规范 8 项与后端一致性 16 项通过。

## 三页签状态与首段校对上线

2026-12-28，M1-11、UI-042。修复提交 `6c783297` 已推至 master。北京时间 22:35:05 独立更新本机 finintel-demo 的 Web。

- 在发布锁内，用当前主线 `backend/.venv/bin/python -B scripts/check_live_recovery.py --service web` 于 22:34:35、22:34:52、22:35:00 和 22:35:13 复查。四次都无受保护对象。核对九个实例健康、原配置、镜像、挂载和回退清单。原 Web `55de461a5404` 的 837 个文件与清单相符。基线 `b509d62a` 和本次提交均由 Git 快照重建，新包非映射文件与此前通过 Chrome 回归的包逐项相同。
- 仅替换 Web 只读静态目录，保留已有静态资源。Compose 使用 `up -d --no-deps --no-build --pull never --wait --wait-timeout 95 web`。新实例 `7989ebef500c` 的 880 个文件逐项核对通过。HTTP 直读 49 个本版文件和 10 条路由通过，入口摘要前缀 `32e4cdbb693d`。Web 和 API 数据库健康检查通过。
- 从切换前到切换后持锁复核，其余八个实例完全一致。录制器 `87c5a0c57fb3` 启动于北京时间 22:32:23，重启次数为 0，镜像、挂载及网络未变。本次未操作录制器、API、Worker 或调度服务，无数据库迁移。
- 本机证据保留在 `data/releases/reading-6c783297-6kXrnM6P/`，含 preflight、manifest、web.verified、verified 和回退清单。回退时须重新持锁核对在用版本、保护状态和原包摘要，只对 Web 使用 web.rollback.json 记录的挂载。若已有新版本则先核对差异。
- 部署后用独立 Chrome 从本机 Web 读取并逐文件校验静态资源。使用隔离测试数据核对等待、处理、失败、无内容、缺稿及在播首段校对四种情况，共 38 个画面通过。真实记录没有停留在这些状态。未模拟业务写入或触发重做，未将模拟结果计作实播验收。
- 已登录本机检查全部 5 场已结束直播，B 站 1 场、抖音 4 场，逐一打开总结、时间轴、逐字稿。1440 和 390 宽度全覆盖，反馈场次另查 320 和 820。36 个阅读画面均有正文，页签图标各一个，无正文重复动效、错误占位或横向溢出。反馈场次展示 5 个时间轴主题和首批 82 个逐字稿段落。早期一场有两个同名过渡主题，时间与来源不同，均可定位。反馈场次的总结中，主题摘要与核心结论仍有语义相近的表述，本次未更改报告内容。
- 抖音一场在 1440 和 390 宽度验证三页签的搜索命中、无结果和退出。无结果只显示一次提示。连同搜索中间态共 49 次界面采样。最初两次实场检查分别遇到 1 次和 2 次头像资源 HTTP 503，整体网络断言未通过。三项阅读接口均返回 200。未请求刷新头像、重做任务或变更平台授权。
- 22:40 新开隔离 Chrome 复验上述五场，36 个阅读画面全部通过，页面错误和 HTTP 失败均为 0。此前返回 503 的三个场次头像请求均恢复为 200，未确认瞬时异常成因。校验过程仅用本机页面只读访问，未将直播原文、截图、登录信息写入仓库。自然在播首段和移动真机仍待验。
- 22:41:29 在其他服务并行发布间隙重新取得发布锁，只读检查仍无保护对象。九个实例健康，本版 Web 实例、文件清单和主线 Web 源码一致，HTTP 49 个文件及 10 条路由复核通过。录制器仍为原实例、原启动时间，重启次数 0。其他服务后续发布以各自记录为准。

## 已有摘要时恢复缺失的概览栏目

2026-12-28，M1-11、UI-042、ADR-317。核对 5 场已发布版本。两场各只有一条结论和一条专题，两者与导语共用引用且分句已被覆盖。原实现只在导语和结论同时缺失时从详述中补概览，因此一场直接进入编号分节，另一场只剩补充要点。两份报告分别有 17、39 条已标注的详述。

- 直播详情与离线预览复用 LiveSummary。summaryLayout 按栏目缺失情况从至少两章已入选正文中前移独立小标题，原章节仍展示完整段落。保留独立结论、专题和补充要点。无需改动供应商、提示词、报告、存储和费用。无合格内容的短稿不强行凑齐卡片。summaryTitle 复用已有的短标题组合规则。正文、检索与复制使用同一套内容。
- 修改前新增 3 项回归均能复现缺卡。初测中长段样例的重复短句被原有去重归为一句，改用不同分句覆盖长度边界。apps/web 目录执行单进程 Vitest 的 LiveSummary、ReadingIndicators、SummaryStatus、LiveWorkbench、LiveProcessing.partial 和 LivePage 共 258 项通过。TypeScript、四个改动文件的 ESLint、Prettier、Vite 构建通过，保留既有大分块提醒。
- 独立 Chrome 用候选静态包读取本机已发布内容，五场在 1240 和 390 宽度均有核心结论及两张专题卡。两场反馈样本加测 320、检索及退出。核对宽栏双列和窄栏单列，未见水平溢出。另查时间轴及逐字稿入口。网络和页面错误均为 0。测试只读，未向仓库写入实场截图、凭据或原文。

### 概览卡片发布与真实场次复验

- 2026-12-28 北京时间 22:51:32，`203837d8` 独立发布本机 Web。基线 `a3dceda2` 已含并行发布的清理预览。两份 Git 快照分别与在用清单和复测构建的非映射文件逐项一致。合并后在 apps/web 执行 `node node_modules/vitest/vitest.mjs run --maxWorkers=1 src/pages/live/{LiveSummary,CleanupPreview,ReadingIndicators,SummaryStatus,LiveWorkbench,LiveProcessing.partial}.test.tsx src/pages/LivePage.test.tsx` 共 260 项通过。仓库根目录 `backend/.venv/bin/python -B apps/web/scripts/test_summary_brief_browser.py <构建目录>` 390、1440 两种宽度通过。Web 文档同步无差异，规范 8 项和后端文档一致性 16 项通过。
- 发布锁内用当前主线 `backend/.venv/bin/python -B scripts/check_live_recovery.py --service web` 于 22:51:06、22:51:20、22:51:27、22:51:39 检查，四次均无受保护对象。仅更新 Web 只读静态目录，保留旧资源。Compose 使用 `up -d --no-deps --no-build --pull never --wait --wait-timeout 95 web`。原 Web `1df1a0deda23` 的 922 个文件、新 Web `9eefa4761870` 的 964 个文件均符合清单。HTTP 49 个本版文件、10 条路由及健康检查通过。九个实例健康，其余八个不变，录制器 `fa247c6952c8` 启动时间 22:41:48、重启 0、镜像、挂载和网络不变。
- 部署后独立 Chrome 直接访问本机站点，入口摘要前缀 `cd8e5b527fb3`。全部五场已发布总结在 1240、390 宽度均有一栏核心结论、两张专题卡。两场反馈样本加测 320 宽度和搜索命中、退出，另在 390 宽度滚到专题区核对两张卡片均可读。检查时间轴和逐字稿可打开。未见水平溢出、页面错误或 HTTP 失败。未重新生成报告，移动真机未验。
- 本机证据目录 `data/releases/reading-203837d8-HYtMx96T/` 包含 preflight、manifest、web.verified、verified、回退清单和挂载。无需迁移。回退须重新持锁、复核最新实例、文件及录制保护，仅对 Web 使用 web.rollback.json 指向的上版只读挂载。后续若已有变更，先核对差异。
