# M1-01 · 平台账号绑定与直播间刷新离线验收

按 ADR-021、025、029、030、039、040，覆盖 AT-031、039～043 和 UI-033、034 的部分场景。本轮限临时 PG17、Unix 套接字和合成平台响应，状态为 mock_only。

## 功能与边界

- 在启用授权通道的博主详情页，选择尚未绑定的平台并输入主页地址。页面默认开启作品监控，直播监控由用户另选。停用档案不显示绑定入口。后续[绑定入口联测](binding-entry.md)已允许在 Fake 模式展开表单，预览禁止提交。
- 只接受 B 站数字 UID 主页或抖音 sec_uid 主页。Collector 通过有效租约核验身份后保存账号，同事务提交脱敏回执。首次解析失败仍保留身份。用户可以单独刷新，不能通过请求体指定直播间。
- 绑定回执为首次保存时的快照。页面完成请求后重读列表，显示后续解析状态。旧版本刷新返回 412，同键同参数重放不重复写入；故障注入验证已绑定 web_rid 在网络异常后仍保留。后续已接入[最近检查状态](live-status.md)。
- 未验证真实 B 站、抖音扫码或浏览器平台响应。API 和 Collector 在同一测试进程中通过真实 Unix 套接字通信，前端另用 MSW。未测试进程强杀，不宣称跨进程恢复全部通过。

## 变更与验证

改动涉及 openapi.yaml、tests/contracts/api-examples.json、backend/src/finintel 下 auth/channel.py、collection/{accounts,binding,creator_api,creator_models}.py 和 main.py，测试见 backend/tests/integration/test_collector_credentials.py。前端涉及 apps/web/src 下 api/{creators,schema}.ts、pages/CreatorsPage.tsx 和同名测试。决策和协议见 ADR-040 与 docs/architecture/api.md。

| 目录 | 命令 | 最终结果 |
|---|---|---|
| 根目录 | `backend/.venv/bin/python scripts/validate_runtime_contracts.py`、`backend/.venv/bin/python scripts/validate_openapi_official.py` | 25 个样本，114 条路径和 115 个 Schema，退出 0 |
| 根目录 | `bash scripts/test_m101_db.sh` | 临时 PG17 集成 7 项通过，含授权缺失、主页校验、绑定后超时、重复回执、版本冲突、刷新成功后再次超时。退出 0 |
| backend | `.venv/bin/ruff check src tests`、`.venv/bin/mypy src tests`、`.venv/bin/pytest -q -m 'not integration'` | 退出 0，116 通过、44 未选中，Starlette TestClient 弃用提示一条 |
| apps/web | `pnpm api:generate`、`pnpm api:check`、`pnpm typecheck`、`pnpm lint`、`pnpm test`、`pnpm build` | 退出 0，27 项通过。Vite 提示主 JS 包约 816 kB |

没有数据库迁移或常驻服务更新。回退按 ADR-040 保留回执。下一步可在隔离环境验证独立 Collector 进程被中断后的恢复与授权失效流程。正式适配器与真实平台验收仍需独立授权。
