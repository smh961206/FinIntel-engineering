# M1-06-SETTINGS-STYLE 系统设置页样式修正

2026-12-30，基线 `6c21100c`。对应 [UI-014、UI-024、UI-027、UI-035](../../design/experience.md)，保留 [ADR-336](../../adr/ADR-336.md) 的八个分区及其操作归属。

## 问题与改动

截图中的「存储与备份」沿用了设置八区的局部样式。与总览、通知中心对照，设置页把公共页头压到 16px、图标缩到 16px，说明移到同一行，分区标题却用 20px。独立的 72rem 宽度上限、整页外框和正文二次内边距还会缩窄内容。

- [设置布局](../../../apps/web/src/pages/SettingsPage.tsx) 沿用工作区边距和公共页头。分区导航单独成卡，正文与其顶端对齐，窄屏切换复用公共按钮。保留原有选中态、键盘收起及来源返回。
- [公共设置组件](../../../apps/web/src/pages/settings/SettingsUi.tsx)、[存储与备份](../../../apps/web/src/pages/settings/StoragePage.tsx)和[运行设置](../../../apps/web/src/pages/settings/RuntimePage.tsx)统一标题、组间距与行内图标。磁盘可用量仍用大号数字，核验时间、备份风险和失败重试继续直接显示。
- [浏览器回归](../../../apps/web/scripts/test_external_services_browser.py) 对照公共页头实际字号，检查外框、图标、分栏间距、标题层级和手机切换按钮的位置。继续执行原八区操作与横向溢出断言。

## 验证与范围

沿用合成接口，未登录运行中的实例，未修改配置、凭据、数据或录制服务。无迁移。回退仅需还原本次 Web 界面改动，线上效果待单独授权发布后复核。

- 在 `apps/web` 运行 `pnpm lint`、`pnpm typecheck`、`pnpm exec vitest run --maxWorkers=1`，均退出 0。104 个文件、1,642 项通过。模拟 DOM 不支持媒体播放的提示不作为播放证据。
- 首次运行 `bash apps/web/scripts/check_ui.sh` 时独立工作树缺 Playwright 环境，14 组未执行。接入已安装的 Python 环境后重跑，12 组通过。设置和提示词两组失败，退出 1，沿用同一份临时构建定向复验。
- 设置原断言要求窄屏抽屉占满视口，实际 390px 视口下为 374px。核对公共右侧抽屉与[已确认的可点击蒙层](../../design/ui-ux/settings.md)，修正参数和凭据两处共用尺寸检查，精确校验 16px 留边，并增加实际点击、还焦、再次打开与 Esc 关闭检查。未改变抽屉实现。复跑 `apps/web/scripts/test_external_services_browser.py`，1440、768、390、320 四档八区全部通过，含主题、切换、草稿、费用定位、存储详情与横向溢出。人工检查通知中心和存储页桌面截图、深色平板视口、390 与 320 窄屏存储页。
- 提示词编辑器首次在 820px 搜索末尾文字时未滚入视口，同一构建单独复跑 `apps/web/scripts/test_prompts_browser.py` 五档全部通过，未修改提示词代码。两组复验命令退出 0，全站 14 组均有通过记录，首次定位失败原因未确认。
- 改动的四个 TSX 文件 `prettier --check` 通过，`pnpm --dir apps/web docs:check` 8 项通过，`python -B scripts/validate_final_design.py` 通过。在 backend 执行 `python -B -m pytest -q tests/test_web_current.py ../scripts/test_task_context.py ../scripts/test_ui_docs.py`，20 项通过，均退出 0。路由、分区清单和业务契约未变。
