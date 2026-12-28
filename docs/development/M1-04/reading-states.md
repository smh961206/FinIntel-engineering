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
