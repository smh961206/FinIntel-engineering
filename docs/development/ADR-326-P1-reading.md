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
