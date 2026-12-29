# 2026-12-29 Web 时间与费用简化

M0-08 · UI-040。与 `50af5a1c` 的[模型设置与 A/B 评测](M3-01/report.md)、`76952dcf` 的[四处交互调整](web-ui-332.md)一起交付。规则见 [ADR-333](../adr/ADR-333.md)。

## 实现与回归范围

- `apps/web/src/lib/utils.ts` 统一常规北京时间与金额，`usage.ts` 统一音频用量。复查总览、通知、博主、直播、任务、提示词和服务设置的直接调用。修正场次标题和继续阅读二次截断分钟的问题，紧凑任务和场次时间可悬停查看秒。
- 账单的「查看精确值」同时切换统计与调用表。示例 `¥18.64260416` 显示为 `¥18.64`，`¥0.04054824` 显示为 `¥0.0405`。零、微额、待结算和待对账分开。按十进制字符串进位，合计直接取接口。单笔合并保持原有精度，避免两个不同金额简写相同时隐藏任务合计。
- `utils.test.ts` 覆盖大额进位、负数、零、微额、跨年和音频进位。`TaskTrace.test.tsx` 核对小额差异。`BillingPage.test.tsx` 和 `test_external_services_browser.py` 覆盖精度切换、来源、筛选、窄屏和账单跳转。保留计价单价、预算输入、任务执行记录、诊断和播放定位精度。
- 无 API、数据库或结算改动。只验收合成数据和本机静态资源，不授权真实模型调用、用户写入或平台访问。真实账单、原生端和手持设备未验。上一轮 320px 播放选项遮挡双行字幕仍单列待处理。开发 Token 不可见。

## 验收记录

- `pnpm --dir apps/web typecheck`、`pnpm --dir apps/web lint`、改动 Python 脚本的 Ruff 检查与格式校验、`backend/.venv/bin/python -B scripts/adr_relations.py --check` 和隔离归档的 `scripts/validate_final_design.py` 均退出 0。
- 在 `apps/web` 运行 `pnpm exec vitest run --maxWorkers=1` 首轮退出 1，1564/1574 通过。3 项用例超时，7 项在等待期内未找到页面元素。同参数复跑 TaskTrace、BillingPage、CreatorMonitoringState、GlossaryPage、OverviewPage、date-range-picker 六个失败文件以及 SceneRoutes，151/151 通过，退出 0。未修改超时和失败用例断言。
- `bash apps/web/scripts/check_ui.sh` 退出 0，14 组隔离 Chrome 回归全部通过。账单 320、390、768、1440px 均检查简洁与精确值切换、状态与 Token 布局。任务六档、提示词五档宽度通过。使用临时构建包和合成数据。

## 本机发布与回退

北京时间 2026-12-29 17:53，finintel-demo Web 从 `f5069210` 切换至 `1554c6ce`。核对前两轮提交均为该版本祖先，Web API 客户端及依赖未变。提交归档通过静态设计校验，`pnpm exec vite build` 退出 0，全部 50 份非映射资源与 Chrome 回归包逐字节一致。

- 持本机发布锁，按主线 `backend/.venv/bin/python -B scripts/check_live_recovery.py --service web` 在预检、准备、切换前和切换后复查，四次退出 0，均无受保护对象。在用 1632 份文件与旧清单一致。沿用镜像与端口，仅更新 Web 只读挂载，Compose 使用 `up -d --no-deps --no-build --pull never --wait web`。
- 新 Web 实例 `285ee708ba0d` 健康。含兼容资源的 1719 个文件、50 个 HTTP 资源及 10 条路由核验通过。其余八个实例未变，录制器 `a28314ac2600` 启动时间、挂载和 0 次重启均不变。未操作 Worker、API、数据库或录制器。
- 本机证据在 `data/releases/precision-web-1554c6ce/web.verified.json`。回退包及配置已核对，未执行回退。如需回退，须在发布锁内重查版本、门禁和挂载，按同目录 `web.rollback.json` 只回退 Web。真实登录后交互未复测。
