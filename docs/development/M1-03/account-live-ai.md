# M1-03、M1-04 平台账号长期自动处理

2026-12-21，依 [ADR-170](../../adr/ADR-170.md) 离线实现，复用 M1-01 博主管理、M1-06 已发布的服务配置和 M3-00 已有提示词。未部署、未购买服务、未给任何实际账号打开开关。

## 配置及行为

博主详情的每张平台账号卡片都有「直播自动处理」。转写、校对、语义分段分别保存，校对和分段均需要转写，可以只用原稿分段。保存前不改变后台。每个新开启的阶段从启用后的新场次生效，关停阻止后续付费请求，已经发出的调用仍需结算。预算调整不重置启用时间。监控及录制独立，关闭 AI 不停录。

账号 PATCH 单独提交 live_ai，沿用会话、CSRF、账号 If-Match 并检查独立策略 revision。返回旧版本冲突时重新加载。通过 settings 保存版本、账号归属、平台身份、长期房间和各阶段生效时间。账号没有启用直播监控、已归档、博主停用、房间未核验或绑定不一致时不准入。不会把原账号的策略复制到替换账号。

## 运行前提

- 默认禁用。仅正式 Worker 支持 FININTEL_ASR_ACCOUNTS=true，要求 live_asr、明确付费启用、人民币系统日月限额和服务中心已发布配置及凭据。与 FININTEL_ASR_SESSIONS、FININTEL_ASR_NEXT_LIVE 互斥。
- FININTEL_CORRECTION_PILOT 和 FININTEL_READING_LAYOUT_PILOT 均使用 session_id 为 account 的配置，各自需要授权的 limit_cny 和 max_calls，实际是否处理由账号阶段开关决定。词库自动采纳沿用原 auto_apply 限制。长期模式不授权人工提示词评测。
- 三阶段共享本平台账号的单场、上海自然日和自然月额度。各上限均须为正，人民币十进制字符串，最多八位小数。预留按账号配置行串行检查，未释放的预留按估算与已入账金额较高值计算，实际账单可能低于占用。已释放的预留不占用。系统、供应商及单阶段限制仍同时有效。每笔成功预留关联当时的开关、限额及策略版本。
- 预算不足进入 WAITING_BUDGET，现有调度器到期复核。跨日只释放当日范围的限制，单场额度不会随日期刷新。已提交或未知费用优先对账。保存更高账号上限不会突破更严格的全局或运营授权。
- 活动场次每轮优先处理，已结束场次分页补偿。三阶段按场次维护游标，一个场次异常保留原进度并继续其余场次。重启依靠业务 Task 与版本恢复，尾窗沿用 ADR-169。
- 无正式数据库迁移。回退先核对在途和未决费用，移除新增长期模式及对应账号路由配置，再恢复旧 Worker 和界面。保留设置、审计、账本及证据。

## 验证记录

| 范围 | 命令与结果 |
|---|---|
| 后端 | backend 下 .venv/bin/ruff format --check、.venv/bin/ruff check、MYPYPATH=tests/integration .venv/bin/mypy，20 文件通过，退出 0 |
| 本地测试 | backend 下 .venv/bin/python -m pytest -q tests/test_{live_policy,config,live_reading_schedule,reading_layout,live_maintenance,real_correction,deepseek_asr,correction_inputs}.py --tb=short，83 项通过，退出 0 |
| 临时库 | bash scripts/test_m1_pipeline.sh --next-live-text，PG17.12 最后一次 7 项全部通过，退出 0（27.48 秒）。覆盖预算拒绝、等待、调额后恢复、第二场累计、不同预算周期 ID、七片转写及校对、两次 Worker 重建、在播与尾窗各一次。使用 HTTP Mock，未访问真实供应商。账号接口测试用授权依赖替身 |
| Web | apps/web 下 pnpm api:generate、pnpm api:check、pnpm exec eslint src/api/creators.ts src/pages/CreatorsPage{,.test}.tsx、pnpm exec tsc --noEmit、pnpm exec vitest run src/pages/CreatorsPage.test.tsx，退出 0，37 项通过。初次全文件测试发现收起状态仍挂载预算输入，改为展开后挂载再复测 |
| 契约 | backend/.venv/bin/python scripts/validate_runtime_contracts.py 和 scripts/validate_openapi_official.py（同一解释器），退出 0 |

前两次门禁为空，仅使用隔离容器。补充平台用户 ID 校验和预留审计后，门禁先发现奇点财情、后发现奇点财情和李大霄的 B 站监控对象。两次均暂停 Docker 操作，未使用豁免。其后两次联调前复查均为空。第三次运行 5 项通过、2 项失败（退出 1），合成流在首段处理完成前结束，另有账号预算测试误用保存前版本号。改为验证保存后的第 3 版，保留在播断言，第四次完整复测 7 项通过。

未部署、未变更生产数据、未使用真实平台账号或付费模型。移动端真机、多小时多博主并发、真实模型质量、跨日实时时钟和实际费用未验收。上轮提示词评测发布 409 不在本专项验收范围。
