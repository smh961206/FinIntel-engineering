# M1-04 直播阅读页签状态

2026-12-28，UI-005、UI-013。离线验证通过，未部署，待实际场次及移动真机复验。开发侧用量不可见，使用本地合成数据，未调用外部服务。

## 本轮调整

总结把标题、徽标、说明和旋转图标叠在一起，时间轴和逐字稿另有一套重复提示。三者现在共用 [ReadingPlaceholder](../../../apps/web/src/pages/live/ReadingPlaceholder.tsx)，沿用现有 Button、Lucide 和主题变量。页签承担运行反馈，正文用静态插图和一句具体进展。阅读区低于 14rem 时收起插图。等待时长、失败建议和当前可用操作独立显示。切换状态不重建相同的任务入口。已有正文、首次读取骨架和读取失败重试沿用原路径。

核对 [进度投影](../../../backend/src/finintel/timeline/progress.py)发现发布版本不可读与未形成逐字稿共用 UNAVAILABLE。总结保留服务端具体原因，页签与阶段提示在无任务编号且已知转写覆盖为零时才标无可用逐字稿。时间轴和逐字稿还要核实当前没有文字。覆盖未知不推断为零。已发布但未读到正文时继续待核对。

## 离线证据

以下最终命令均退出 0。Web 命令在 apps/web 目录执行，浏览器用隔离临时目录、Chrome 自身沙箱和合成录像，所有网络请求均由测试夹具处理。

- `pnpm exec vitest run --maxWorkers=1 src/pages/live/{SummaryStatus,LiveWorkbench,ReadingIndicators,LiveProcessing.partial,ProgressPanel,LiveWorkbench.transcript}.test.tsx src/pages/LivePage.test.tsx` 共 254 项。覆盖八种总结状态、等待切换时的焦点、键盘切换、错误与恢复、空稿、按场次筛选和正文替换。初测补齐已下播样本的离线状态，按当前页签查询同名入口。并发回归一次失权用例超时，保留原断言和超时设置，单进程调度全组复测通过。
- `pnpm typecheck`、改动文件 ESLint 与 Prettier、`pnpm exec vite build --outDir <临时目录>` 通过。构建仍提示部分分块超过 500 kB。jsdom 无完整媒体播放能力，播放另用 Chrome 核查。
- 仓库根目录运行 `backend/.venv/bin/python -B apps/web/scripts/test_summary_brief_browser.py <构建目录>`，390、1440 宽度的三页签任务链接、正文无重复动效、减少动效、正式稿替换通过。脚本 Ruff 检查与格式通过。另用临时夹具检查 320、390、820、1440 宽度，含深色、键盘及 179 像素高的阅读区。320 和 1440 各覆盖全部八种总结状态，样本没有横向溢出或操作裁切。
- `pnpm docs:sync` 无清单差异，`pnpm docs:check` 8 项通过。backend 目录 `.venv/bin/python -m pytest -q tests/test_web_current.py ../scripts/test_task_context.py` 16 项通过。

仅修改 Web 展示和测试，不改变任务、费用、接口或数据库。无迁移，回退本次 Web 变更即可恢复原展示。未触发部署门禁或切换任何服务。后续按授权核对真实场次的长提示和真机触控。
