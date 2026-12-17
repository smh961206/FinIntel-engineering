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
