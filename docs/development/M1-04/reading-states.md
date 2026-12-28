# M1-04 直播阅读页签状态

2026-12-28，UI-005、UI-013。已独立部署本机 Web，待实际场次及移动真机复验。开发侧用量不可见，使用本地合成数据，未调用外部服务。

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

2026-12-28，M1-11、UI-042，关联 UI-005、UI-013。本节记录本地候选版本，前文的部署和实场结论只对应当时的版本。

- 旧版把失败和提醒合并成橙色，等待与处理共用同一套叠纸插图。ReadingIndicators 与 ReadingPlaceholder 现共用状态颜色。文档、时间节点、声波分别表示总结、时间轴、逐字稿。等待使用琥珀色和虚线、空心或低幅形态，处理使用蓝色和实线、实心或高幅形态。失败的图标、插图和标题均为红色。只有页签带动效。空态保留必要的文字和操作，去掉正文插图。
- SummaryStatus 按等待原因精简标题，延迟时保留时长。页签提示与处理进度保留完整原因。对账提醒保留自动重发限制。任务先报错时正文跟随失败状态。缺稿提示仅在已知转写覆盖为零、无任务编号且状态为不可用时使用。已发布版本读取异常另行处理。
- 隔离 Chrome 在 1440 × 900 和 390 × 844 各检查三页签的等待、处理、失败、暂无内容、未形成可用逐字稿五种情况，另核对在播首段有原稿时的等待、处理、失败、无明确任务四种情况。共 38 张本地模拟截图。核对页签图标与正文插图颜色、失败标题、动效数量、按钮可见范围、首段任务链接和原稿隔离。新版未实场验收或真机验收。未切换 Web、录制器及其他服务，无迁移。回退只需还原本次 Web 改动。
- 合入导航改动后基于 `bc00628c` 工作区复测。apps/web 下 `node node_modules/vitest/vitest.mjs run --maxWorkers=1 src/pages/live/{ReadingIndicators,LiveWorkbench.editions,LiveWorkbench,LiveWorkbench.transcript,LiveProcessing.partial,SummaryStatus,ProgressPanel}.test.tsx src/pages/LivePage.test.tsx` 269 项通过。Vite 临时构建与仓库根目录 `backend/.venv/bin/python -B apps/web/scripts/test_summary_brief_browser.py <构建目录>` 两种宽度通过，包含减少动效、正式稿替换及任务链接。保留既有大分块警告。jsdom 不支持的媒体加载由 Chrome 合成回放补测。
- `tsc --noEmit`、变更文件 ESLint 和 Prettier、`pnpm --dir apps/web docs:sync`、`pnpm --dir apps/web docs:check` 以及 backend 下 `.venv/bin/python -B -m pytest -q tests/test_web_current.py ../scripts/test_task_context.py` 均退出 0，清单无差异，Web 规范 8 项与后端一致性 16 项通过。
