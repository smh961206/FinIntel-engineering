# M1-01 博主管理与档案交互验收

2026-12-17。依据 UI 7.9、UI-033～035、AT-031、AT-039/041 和 ADR-025、029、030、040。仅调整展示和交互，沿用现有授权、版本校验、幂等回执和唯一直播平台规则。

## 页面与交互

- apps/web/src/pages/CreatorDirectory.tsx 使用 shadcn/ui 对话框创建档案，保留重试幂等键。可按名称或平台 ID 搜索，按启用、停用、未绑定筛选。只覆盖已加载的分页。最近检查和异常独立呈现。
- CreatorsPage.tsx 默认只读展示博主名称，按需编辑，支持回车保存、Esc 放弃及停用确认。账号卡片分开展示房间标识、开播状态及最近检查时间。作品监控保留原生复选框语义和键盘操作。直播平台单选。
- CreatorBinding.tsx、creatorUi.tsx、creatorConfig.ts 复用仓库的 Button、Badge、Input、Select、Skeleton、Dialog 和 Tailwind CSS 容器查询。AppShell.tsx、platformAuthContext.ts、PlatformAuthStatus.tsx 共享非持久化授权面板状态。绑定时打开授权面板优先显示所选平台，保留输入，不自动扫码。
- 基于本机 8080 的沙箱 Chrome 只读检查覆盖浅色及深色主题，深色 320、390、820、1360 像素和浅色 390、820、1360 像素两页均无横向滚动。验证创建弹窗、编辑取消、停用取消及抖音授权优先展示。未对真实博主提交修改或发起扫码。

## 测试及回退

- apps/web 下执行 `pnpm test`、`pnpm lint`、`pnpm build` 与变更文件 `pnpm exec prettier --check`，均退出 0。7 个测试文件，34 项通过。Vite 提示主包约 830 kB。
- 根目录 `bash scripts/test_m101_compose.sh web` 退出 0，隔离项目验证合成双平台绑定、重启复用、撤销与恢复、回退和重新启用。脚本为 scripts/m101_compose_web.py。
- 根目录 `M101_BROWSER=1 M101_JOINT=1 bash scripts/test_m101_db.sh` 首次遇到 Chrome 开关名称匹配失败。补齐可访问名称与点击区域后重跑退出 0。9 项 PG17 和 2 项联合测试通过，另验证双页编辑冲突保留草稿、停用确认和模拟模式禁用绑定。脚本为 scripts/m101_joint.py 与 scripts/m101_creator_browser.py。
- 未添加依赖，无数据库或 API 迁移。回退时同步还原上述页面、组件和对应测试，重新构建前端。当前演示环境只读挂载 dist，刷新页面即可加载。抖音人工安全验证和独立测试身份过期恢复仍属未验收项。

## 2026-12-18 与任务页对齐

M1-01，沿用 UI 7.9 和 FR-01。CreatorDirectory.tsx 保留桌面表头、快捷筛选和行链接，窄屏每个账号独立显示名称、监控标签及检查时间。CreatorsPage.tsx 沿用任务详情的紧凑操作区，刷新仅读取本地档案和账号，区别于平台资料刷新。列表和详情之间保留搜索及筛选，搜索框 Esc 清空关键词。CreatorsPage.test.tsx 覆盖账号定位、返回及 Esc。

- apps/web 执行 `pnpm test src/pages/CreatorsPage.test.tsx src/pages/TasksPage.test.tsx`，23 项通过。对以上三文件执行 `pnpm exec eslint` 和 `pnpm exec prettier --check`，以及 `pnpm build --outDir /private/tmp/creator-ui.iSPt71/final` 均退出 0。主包 882 kB，保留体积警告。
- 全量 `pnpm test` 退出 1，98 项通过，AuthorizationActions.test.tsx 的 4 项弹窗测试失败。临时副本替换为 HEAD 的两份页面源码后仍复现。全量 `pnpm lint` 退出 1，build-handoff.mjs 第 16 行 process 未定义。下一步可独立排查这两项。
- 本机 finintel-demo-web-1 直接挂载 dist，先复制 JS/CSS 再原子替换入口。临时验证脚本 `node /private/tmp/creator-ui.iSPt71/check.cjs deployed` 退出 0。Chrome 沙箱读取 127.0.0.1:8080 的 index-28Tuno5r.js，模拟 API，320、390、820、1360 像素下两页无横向溢出，账号跳转后返回保留关键词。未验证真实授权或采集。无迁移，保留旧资源，临时回退入口为 /private/tmp/creator-ui.iSPt71/previous.html。

## 2026-12-18 博主管理只展示基础信息与设置

M1-01，UI 7.9。此项取代早期页面展示历史开播结果与最近检查时间的要求。CreatorDirectory.tsx 采用五列表头、紧凑的平台及账号标识行。CreatorsPage.tsx、CreatorBinding.tsx 将房间标识和操作排为可换行的一行，保留账号绑定异常、核验和监控设置。已核验的账号隐藏历史检测异常。更新 CreatorsPage.test.tsx 与 scripts 下的 m101_creator_browser.py、m101_joint.py、m101_compose_web.py 相关页面断言，保留后端检测逻辑。

- apps/web 下运行 `pnpm test src/App.test.tsx src/pages/LivePage.test.tsx src/pages/CreatorsPage.test.tsx src/pages/TasksPage.test.tsx`，49 项通过。变更文件 ESLint、三个 Python 脚本 Ruff 检查和 `pnpm build --outDir /private/tmp/creator-settings.6fVqV9/final` 均退出 0。未运行 PG17、Compose 联合测试或真实平台检测。
- 发布本机 Web index-kA1pCL-e.js 后，`node /private/tmp/creator-settings.6fVqV9/check.cjs deployed` 和 `node /private/tmp/live-overview.SbkcqE/check.cjs deployed kA1pCL-e` 退出 0。Chrome 沙箱使用模拟 API 检查四页四种宽度，无横向溢出，账户定位、筛选恢复、手动编辑与核验仍可用。无数据迁移，临时回退入口 /private/tmp/creator-settings.6fVqV9/previous.html，保留旧资源。后续可独立排查已有授权弹窗测试失败。
