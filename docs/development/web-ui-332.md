# 2026-12-29 四处 Web 交互调整

基线 `50af5a1c`。用户按截图确认的操作范围见 [ADR-332](../adr/ADR-332.md)。在本机静态构建上使用合成数据验证。未部署、未迁移、未连接真实账号或供应商，未操作录制器。开发 Token 不可见。纯 Web 变更可通过恢复先前静态包回退。

| 任务与验收 | 原因与处理 | 回归入口 |
|---|---|---|
| M1-11 · UI-042 | 重点收藏箭头原宽 28px、高 36px。图标单独显示时宽高相同，触屏为 44px。保留数量和循环文字 | `test_live_lookup.py --player-only` |
| M1-08 · UI-037 | 移除任务详情抽屉宽度开关和状态。桌面 440px，窄屏全宽，保留三区导航、任务和费用定位 | `TasksPage.test.tsx`、`test_task_detail_browser.py` |
| M3-00 · UI-019 | 删除模板目录独立收放操作和偏好读写。保留目录搜索、专注模式及窄屏开合 | `test_prompts_browser.py` |
| M1-06 · UI-014 | 自动表格布局下，费用长文挤压状态、用量和服务。明确列宽，任务列占剩余空间，窄屏改为分组行。复用金额格式和计价来源，不改变查询、聚合与任务链接 | `BillingPage.test.tsx`、`test_external_services_browser.py` |

## 离线结果

- `pnpm typecheck`、`pnpm lint`、改动脚本 Ruff 检查及 `backend/.venv/bin/python -B scripts/adr_relations.py --check` 退出 0。工作区 `scripts/validate_final_design.py` 的本机配置存在性断言失败，未读取、移动或删除配置。在 Git 归档叠加本轮修改的临时副本复核通过。
- `bash apps/web/scripts/check_ui.sh` 14 组通过，退出 0。抽屉在六种宽度下验证固定宽度和导航，提示词目录在五种宽度下验证。复核截图后调整预留编号字体与列间距，重新构建，定向 ESLint 及 `test_external_services_browser.py` 在 320、390、768、1440px 复验通过。五位数 Token、模型、已结算、来源和定位链接均单行，保留金额精度。截图见本机临时目录 `/private/tmp/finintel-four.QB6hZL` 和 `finintel-ui.jQnn3z`。
- `test_live_lookup.py --player-only` 退出 1，320×640 下「更多播放选项」遮挡字幕。临时测量脚本 `measure.py` 在同一份合成回放中分别应用新旧箭头宽度，选项底部均为 277px，双行字幕顶部均为 253px。该既有问题暂缓，原断言保留。独立执行同目录 `bookmark.py`，320px 触屏箭头 44×44、1440px 桌面箭头 36×36，圆角、展开、关闭、收藏、同步、备注、循环、移除均通过，退出 0。未做真机和已部署页面验收。
- 在 `apps/web` 运行 `pnpm exec vitest run --maxWorkers=1`，首轮退出 1，1566/1572 通过。任务列表、博主与刷新相关 6 例未在等待期内找到页面元素。相同参数单独复跑 `taskListScope`、`CreatorsPage`、`CreatorMonitoringState`、`DetailNotFound`、`queryRefresh`、`PanelHeader` 和最终版 `BillingPage` 七个测试文件，144/144 通过，退出 0。未改动失败用例或超时设置。
