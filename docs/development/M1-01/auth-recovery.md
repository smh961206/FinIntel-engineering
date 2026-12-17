# M1-01 · 授权等待与确认回执

2026-12-17。按 ADR-040、041、043、044，补充 AT-018、UI-007 和任务恢复验证。只在临时 PG17、合成凭据与本地 Unix 通道验证。

## 结果

- 平台任务缺少有效凭据时从 Worker 进入 WAITING_AUTH，不触发扫码。合成扫码确认后，Collector 在事务外复验。复验成功的任务按新代次入队，重新执行完成。前代执行写入被拒绝。
- 暂停后继续仍须复验。其他平台、无平台标记、已取消、平台检查未知、权限不足和待对账均不能放行。即使每批只取一个任务，排在最前的未知费用也不会占用恢复名额。仅剩未决费用时不触发平台复验。
- 模拟 Collector 已提交复用授权的结果但 API 未收到，原键重试取得确认回执，未增加平台核验次数。模拟未获得确认时，首次返回 503，同键返回 409，仅派送一次。此场景在同一测试进程经 Unix 套接字执行，独立进程强制中断范围见 [browser-restart.md](browser-restart.md)。
- 无平台标记的历史 WAITING_AUTH 和 AI 工具权限等待保持阻塞，需按来源核对权限。不能用重新登录直播平台解除 AI 工具权限限制。

## 代码与验证

后端改动位于 src/finintel 下 auth/{channel,platform_api,platform_sessions}.py、runtime/{service,worker}.py。验证位于 tests/integration 下 test_collector_credentials.py、test_runtime_integration.py 与 test_ai_runtime_integration.py。以下命令最终均退出 0。

| 目录 | 命令 | 验证范围 |
|---|---|---|
| 根目录 | `bash scripts/test_m101_db.sh` | 9 项集成通过，直接调用 Collector 使用的恢复方法，不依赖周期定时 |
| 临时脚本目录 | `FININTEL_M004_TARGET=tests/integration/test_runtime_integration.py bash scripts/test_m0_04.sh` | 独立项目与回环端口 56596，13 项通过 |
| 临时脚本目录 | `bash scripts/test_m0_06.sh` | 独立项目与回环端口 56597，11 项 AI 集成及 1 项重复的 Worker 中断测试通过 |
| backend | `.venv/bin/pytest -q -m 'not integration'` | 117 项通过，46 未选中，Starlette 测试客户端弃用提示一条 |
| backend | `.venv/bin/ruff check src tests`、`.venv/bin/ruff format --check` 指定改动的 8 个 Python 文件 | 通过 |
| backend | `uv run --offline --isolated --frozen --extra browser mypy src tests` | 124 个文件通过 |

M0 脚本使用临时输出目录，复用工作区后端与配置，未覆盖原验收证据。M0 两组验证先于最终 Worker 接入及候选筛选调整，最终版本已重跑 M1-01 集成和非集成测试。无生产迁移、真实登录、付费或常驻部署。回滚需保留未决记录并暂停授权等待调度。下一步可离线联测独立 Collector、隔离 Chrome 和 API 的全流程及实际定时恢复。正式登录过期重登尚未验收。
