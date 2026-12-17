# M1-01 · UI-034 长期直播间与开播状态

2026-12-17，依据 ADR-029、030 和 AT-041、042。验收范围为离线合成平台响应。真实平台和持续监控未验收。

## 页面和接口

- 博主详情先显示长期直播间标识及其绑定状态，再显示上次检查时直播中、未开播或未知，以及北京时间。没有检查时间时显示暂未检查。列表的直播监控开关不表示正在直播。网络检查失败不再把已验证的地址标成绑定失败。
- Account 增加只读 live_status，时间沿用同次查询的 room_checked_at。刷新回执记录该次检查结果，历史回执缺少该字段时返回 UNKNOWN。绑定回执对应刚保存身份的时点，前端会重读列表。
- 账号和博主列表按页批量查询已有的 account.room_checked 审计记录，按数值版本选取最新结果。监控配置变更会增加版本但不清除观测。若并发刷新的检查版本超过本次读取的账号版本，保守返回 UNKNOWN。缺少可用检查记录也不推断为未开播。未改动数据库、授权或调度。
- 修改范围包括 openapi.yaml、tests/contracts/api-examples.json、docs/architecture/api.md、docs/design/ui-ux.md、后端 collection 下的 creator_models、creator_query、creator_api、accounts、binding，前端生成的 schema.ts、CreatorsPage 及其测试，以及 scripts/m101_joint.py、scripts/m101_creator_browser.py。

## 验证

| 目录 | 命令 | 结果 |
|---|---|---|
| 根目录 | `backend/.venv/bin/python scripts/validate_runtime_contracts.py` | 退出 0，27 项 DTO 样本，含绑定枚举误作开播状态的反例 |
| backend | `.venv/bin/pytest -q -m 'not integration'` | 退出 0，117 通过，46 未选，Starlette 测试客户端弃用警告 |
| backend | `.venv/bin/ruff check src/finintel/collection ../scripts/m101_{joint,creator_browser}.py` 及同范围 `ruff format --check` | 退出 0 |
| backend | `MYPYPATH=tests/integration:../scripts uv run --offline --isolated --frozen --extra browser mypy src tests ../scripts/m101_joint.py ../scripts/m101_creator_browser.py` | 退出 0，126 个文件 |
| apps/web | `pnpm api:generate`、`pnpm api:check`、`pnpm typecheck`、`pnpm test`、`pnpm build`、`pnpm lint`、`pnpm exec prettier --check src/pages/CreatorsPage{,.test}.tsx` | 最终均退出 0，30 项测试通过。已修正首次 lint 的冗余空值判断。Vite 主包超过 500 kB 提示仍在 |
| 根目录 | `backend/.venv/bin/python -m openapi_spec_validator openapi.yaml` | 退出 0 |
| 根目录 | `M101_BROWSER=1 M101_JOINT=1 bash scripts/test_m101_db.sh` | 退出 0，9 项集成及 1 项联合测试通过。六次抖音检查的响应与重读结果一致。沙箱 Chrome 加载构建后的页面，确认抖音 666 直播中、B 站 123 未开播与北京时间，博主编辑冲突和刷新回读通过 |

## 限制和回退

无新增迁移。回退时同步还原前后端和契约，保留历史账号与审计。尚未测大规模审计表的查询耗时。下一步可在离线模式验证正式入口装配，保持默认 Fake，不启用真实登录、后台轮询和录制。
