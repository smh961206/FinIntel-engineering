# M1-02 后台开播检测与工作台

2026-12-18，依据 FR-02.1、FR-02.2、AT-041 和 [ADR-060](../../adr/ADR-060.md)。本次交付状态检测。取流、录制、转写和作品监听未启用。

## 使用和验收

博主管理的直播开关决定监控对象。总览和实时直播页展示同一份本地状态，前台每 10 秒读取一次受会话保护的 GET /api/v1/live-monitors。离开页面后 Collector 继续工作。目标周期为每账号 30 秒，平台内错峰，耗时、限流和人工操作会延长间隔。最近成功结果超过 75 秒未更新时降级为未知。登录失效请检查平台授权。连续四次临时失败或取消人工验证后，先检查连接和授权，再重新开启该账号监控。限频期限不因切换开关而缩短。

- 真实本机部署的第一、二轮观测（北京时间）均为未开播。B 站已核验房间 05:07:46、05:08:17，抖音已核验房间 05:07:46、05:08:17，抖音手填待核验房间 05:08:01、05:08:32。未改用户配置。API 与 Collector 健康，匿名查询返回 401。API 容器运行 monitor_page 返回 3 行。工作台静态资源已核对。
- 05:09:38 重启 Collector 后，三条监控分别在 05:09:48、05:09:50、05:10:03 恢复更新，API 投影与游标一致。
- 待真实开播后，以工作台状态和本地 audit_log 的 account.live_changed 记录核对。仅保存平台、绑定版本、前后状态、内部对象与记录时间。首次看到 LIVE 或上次已知状态发生变化时记录，UNKNOWN 不推断下播。记录时间是发现时间。没有媒体会话时仍可显示直播中。
- 开播变化用临时数据库及合成平台数据验证。真实开播时延、平台限频、人工验证恢复和真实凭证失效仍待验收。

## 变更及复核

- backend/src/finintel 下 collection/live_poll.py、entrypoints/auth_collector.py、auth/{browser,scan_network,douyin_session,platform_sessions,poll_errors}.py 负责调度、授权请求和退避。live_read.py 只读投影。复用 monitor_cursors 和 audit_log，无迁移。
- openapi.yaml、tests/contracts/api-examples.json 及 apps/web/src 下 api/{schema,live}.ts、pages/{LiveMonitors,OverviewPage,LivePage}.tsx、test/server.ts 和 pages/LivePage.test.tsx。运行 node scripts/generate-api.mjs 生成类型。
- 下列命令均退出 0。backend 下对上述文件及 tests/integration/test_collector_credentials.py 执行 .venv/bin/ruff check、uv run --offline --isolated --frozen --extra browser mypy。执行 .venv/bin/python -m pytest -q tests/test_openapi_contract.py tests/test_auth_scan_network.py tests/test_recording_bili.py 通过 35 项。仓库根目录 bash scripts/test_m101_db.sh 通过 10 项，包含状态变化、去重及平台切换。apps/web 下变更文件通过 ESLint，tsc --noEmit、vitest run src/pages/LivePage.test.tsx src/App.test.tsx（24 项）、vite build --outDir dist-monitor 成功，主包超过 500 kB 有构建提示。
- 回滚时撤回 Collector 调度入口并重启，恢复上一版前端入口和 API。保留既有绑定、游标及审计。仅停止单个账号可在博主管理关闭其直播监控。

## 2026-12-18 总览与实时直播监控展示

M1-02，FR-02、UI 7.1/7.2、ADR-060。前端变更位于 apps/web/src/pages 下的 LivePage.tsx、LiveMonitors.tsx、useLiveMonitors.ts、creatorUi.tsx、OverviewPage.tsx 及 LivePage.test.tsx 和 apps/web/src/App.test.tsx。复用本地博主分页数据，按监控账号 ID、博主 ID 和平台匹配昵称。仅尝试对应平台头像。总览各区域独立处理加载和错误，监控失败时仍可查看任务。

- apps/web 执行 `pnpm test src/App.test.tsx src/pages/LivePage.test.tsx src/pages/CreatorsPage.test.tsx src/pages/TasksPage.test.tsx` 退出 0，49 项通过。变更文件 `pnpm exec eslint`、`pnpm exec prettier --check` 与 `pnpm build --outDir /private/tmp/live-overview.SbkcqE/final` 均退出 0。主包约 885 kB。
- 全量 `pnpm test` 退出 1，100 项通过，AuthorizationActions.test.tsx 原有 4 项失败。后续可单独排查授权弹窗测试。
- 本机部署 index-Dh7PHrnP.js，`node /private/tmp/live-overview.SbkcqE/check.cjs deployed Dh7PHrnP` 退出 0。Chrome 沙箱模拟 API 验证 320、390、820、1360 像素下无横向溢出，账号头像、悬停提示、总览筛选与系统展开可用。未访问真实平台，未验收实际头像及直播采集。无 API 或数据库迁移。保留旧资源，回退可恢复 /private/tmp/live-overview.SbkcqE/previous.html 为 dist/index.html。
