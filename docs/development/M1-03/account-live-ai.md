# M1-03 直播自动处理

按 [ADR-179](../../adr/ADR-179.md)，授权范围内的直播默认执行五阶段处理，常规调用保留费用登记和对账。按 [ADR-293](../../adr/ADR-293.md) 和 [ADR-304](../../adr/ADR-304.md)，新校对统一经过大模型。以下为升级前的历史设置及验证记录，旧接口、阶段开关与 `auto_apply` 已退出使用。

2026-12-21，按 [ADR-173](../../adr/ADR-173.md) 修订 ADR-170。复用 M1-01 博主管理、M1-04 分段处理、M1-06 已发布服务配置及已有提示词。首轮为离线验证。2026-12-21 后续已在本机部署长期模式，详见[启用记录](../M1-07.md#长期模式启用记录)。

## 操作与生效范围

- 「系统设置 → 直播自动处理」维护全局默认值，初始关闭。这里的金额是每位博主各自的额度，服务管理中心的系统总额仍同时生效。
- 「博主管理 → 博主详情 → 直播自动处理」默认继承全局设置。独立配置对该博主全部平台生效。保存恢复继承时清除独立配置，后续全局修改直接生效。平台卡片只保留账号管理和独立监控。
- 每阶段从最近开始连续启用时算起。仅调额或切换来源且该阶段连续开启，既有场次可以继续。关停后重新开启的阶段仅处理新的场次。关闭阻止后续调用，已发请求照常结算。各平台直播监控和录制不受影响。
- 无账号也可保存博主配置。仅启用的博主、未归档且已核验房间并打开直播监控的当前账号可在匹配场次执行。

## 接口及兼容

全局使用 `GET/PUT /settings/live-ai`，博主使用 `GET/PUT /creators/{creator_id}/live-ai`。均要求已登录，写入要求 CSRF 和对应策略的 If-Match，初始版本为 0。博主写入显式提交 `custom` 和 `global_revision`。空值表示继承，独立配置整体替换。涉及继承时同时核对读取时的全局版本，冲突返回 412。

通过 settings 独立记录 `live.ai.global.v1` 与 `live.ai.creator.v1.<博主 ID>`，保留各阶段启用时间。全局变更不逐个覆盖博主。旧账号策略保留供核对，新 Worker 忽略旧键，账号 PATCH 拒绝 live_ai。上线与回退均先关闭长期模式并核对未决费用和授权，不能混跑两版长期 Worker。无需新增表、修改录制或重写历史账本。

## 运行前提

- 默认禁用。仅正式 Worker 支持 FININTEL_ASR_ACCOUNTS=true，要求 live_asr、明确付费启用、人民币系统日月限额和服务中心已发布配置及凭据。与 FININTEL_ASR_SESSIONS、FININTEL_ASR_NEXT_LIVE 互斥。
- FININTEL_CORRECTION_PILOT 和 FININTEL_READING_LAYOUT_PILOT 均使用 session_id 为 account 的配置，各自需要授权的 limit_cny 和 max_calls，实际是否处理由博主生效的阶段开关决定。词库自动采纳沿用原 auto_apply 限制。长期模式不授权人工提示词评测。
- 按 ADR-174，实时主题时间轴和下播整场总结默认关闭，均依赖转写，可独立选择。长期分析另需 Worker 的 FININTEL_ANALYSIS_PILOT 明确指定 account、单场金额和次数，PT-003/004/010 合计受限。默认 PT-010 还需独立加载已授权的 Pro 路由。
- 各阶段共享单场额度，同一博主跨平台共享上海自然日和自然月额度。各上限均须为正，人民币十进制字符串，最多八位小数。预留在全局共享锁下按博主串行检查，未释放的预留按估算与已入账金额较高值计算，实际账单可能低于占用。已释放的预留不占用。系统、供应商及单阶段限制仍同时有效。每笔成功预留关联当时的开关、限额及策略版本。
- 预算不足进入 WAITING_BUDGET，现有调度器到期复核。跨日只释放当日范围的限制，单场额度不会随日期刷新。已提交或未知费用优先对账。保存更高博主上限不会突破更严格的全局或运营授权。
- 活动场次每轮优先处理，已结束场次分页补偿。各阶段按场次维护游标，一个场次异常保留原进度并继续其余场次。重启依靠业务 Task 与版本恢复，尾窗沿用 ADR-169。
- 无正式数据库迁移。回退先核对在途和未决费用，移除新增长期模式及对应账号路由配置，再恢复旧 Worker 和界面。保留设置、审计、账本及证据。

## ADR-173 验证记录

本轮覆盖 FR-01 的设置范围，以及 M1-03、M1-04 中的阶段准入、费用等待、恢复和跨场隔离。未将 AT-004、AT-005、真实服务质量或正式发布标为通过。

| 范围 | 实际命令与结果 |
|---|---|
| 后端 | 在 backend 运行 `.venv/bin/python -m pytest -q tests/test_{live_policy,config,live_reading_schedule,reading_layout,live_maintenance,real_correction,deepseek_asr,correction_inputs}.py --tb=short`，85 项通过。另运行 `.venv/bin/python -m pytest -q tests/test_openapi_contract.py --tb=short`，6 项通过。相关文件 `.venv/bin/ruff check`、`.venv/bin/ruff format --check` 和 `MYPYPATH=tests/integration .venv/bin/mypy` 通过。首次 mypy 发现单场查询返回类型不明确，Ruff 发现组合断言，修正后均退出 0 |
| 临时库 | `bash scripts/test_m1_pipeline.sh --next-live-text`，PG 17.12 首轮 15 项、补充跨平台月额度、预留审计、恢复继承版本冲突及并行增量后 16 项通过，均退出 0。覆盖全局变更、双博主隔离、阶段重启不追溯、旧接口拒绝、双平台共享日月预算、房间异常、单场等待后调额恢复。账号接口使用会话和 CSRF 依赖替身，供应商为 HTTP Mock |
| 接口 | 根目录 `backend/.venv/bin/python scripts/validate_runtime_contracts.py` 与 `backend/.venv/bin/python scripts/validate_openapi_official.py`，apps/web 下 `pnpm api:generate` 和 `pnpm api:check`，退出 0 |
| Web | 在 apps/web 运行 `pnpm exec vitest run --maxWorkers=1 src/pages/CreatorsPage.test.tsx src/pages/SettingsPage.test.tsx src/pages/settings/ExternalServicesPage.test.tsx`，43 项通过。相关文件 `pnpm exec eslint`、`pnpm exec prettier --check`、`pnpm exec tsc --noEmit`、`pnpm exec vite build --outDir "$D/build"` 均退出 0，构建保留大包警告。D 为本次临时目录 |
| 浏览器 | 根目录 `FININTEL_UI_BUNDLE="$D/build" backend/.venv/bin/python apps/web/scripts/test_live_ai_browser.py`，退出 0。Chrome 开启沙箱并拦截页面请求，1440、768、390、320 像素宽度验证布局、独立预算保存、修改全局后独立预算不变和恢复继承 |

静态设计在无密钥、仅含已登记 ADR 的临时目录运行 `backend/.venv/bin/python "$D/scripts/validate_final_design.py"`。首次缺少已有 CI 证据路径，退出 1。补齐临时目录的 .github 链接后退出 0，59 个任务依赖无环，195 项验收及 POC 映射，173 份已登记 ADR。未覆盖并行编写中的 ADR-174。

两次临时库联调前均只读检查 finintel-demo 实际目标。受保护直播会话、直播监控、录制运行及有效租约均为零，未使用申明辉豁免。未改动在用服务或生产数据。下一步可离线验证多 Worker 并发预留及跨日边界。

## ADR-170 历史验证记录

| 范围 | 命令与结果 |
|---|---|
| 后端 | backend 下 .venv/bin/ruff format --check、.venv/bin/ruff check、MYPYPATH=tests/integration .venv/bin/mypy，20 文件通过，退出 0 |
| 本地测试 | backend 下 .venv/bin/python -m pytest -q tests/test_{live_policy,config,live_reading_schedule,reading_layout,live_maintenance,real_correction,deepseek_asr,correction_inputs}.py --tb=short，83 项通过，退出 0 |
| 临时库 | bash scripts/test_m1_pipeline.sh --next-live-text，PG17.12 最后一次 7 项全部通过，退出 0（27.48 秒）。覆盖预算拒绝、等待、调额后恢复、第二场累计、不同预算周期 ID、七片转写及校对、两次 Worker 重建、在播与尾窗各一次。使用 HTTP Mock，未访问真实供应商。账号接口测试用授权依赖替身 |
| Web | apps/web 下 pnpm api:generate、pnpm api:check、pnpm exec eslint src/api/creators.ts src/pages/CreatorsPage{,.test}.tsx、pnpm exec tsc --noEmit、pnpm exec vitest run src/pages/CreatorsPage.test.tsx，退出 0，37 项通过。初次全文件测试发现收起状态仍挂载预算输入，改为展开后挂载再复测 |
| 契约 | backend/.venv/bin/python scripts/validate_runtime_contracts.py 和 scripts/validate_openapi_official.py（同一解释器），退出 0 |

前两次门禁为空，仅使用隔离容器。补充平台用户 ID 校验和预留审计后，门禁先发现奇点财情、后发现奇点财情和李大霄的 B 站监控对象。两次均暂停 Docker 操作，未使用豁免。其后两次联调前复查均为空。第三次运行 5 项通过、2 项失败（退出 1），合成流在首段处理完成前结束，另有账号预算测试误用保存前版本号。改为验证保存后的第 3 版，保留在播断言，第四次完整复测 7 项通过。

早期离线专项未部署、未变更生产数据、未使用真实平台账号或付费模型。移动端真机、多小时多博主并发、真实模型质量、跨日实时时钟和实际费用未验收。上轮提示词评测发布 409 不在本专项验收范围。

## 2026-12-21 长期系统预算改版（ADR-176）

本节更新前文长期模式的系统总额来源。外部服务页保存的日月金额统一生效，长期 Worker 已移除 FININTEL_DAILY_LIMIT 和 FININTEL_MONTHLY_LIMIT。系统账期余额按上限减已用和调用预留计算，低于零显示零。博主预算沿用逐笔保守估算，可能先于系统实际用量耗尽。仍须满足付费授权、场次、模型和次数等限制。单场试用与模拟模式保留各自约束。

下播预留是单场内的分配规则。例如单场 3 元，预留 0.5 元，转写至实时主题四阶段累计最多占用 2.5 元。下播重建与汇总可以使用本场全部剩余预算，不能突破系统及博主的日月限制。预留值默认 0，单独配置博主时也可修改。因预留等待的文字任务保留，尾窗后可按有效原文生成带缺口的报告。已提交或费用未知的任务仍需核对。

### 验证记录

- 在 backend 运行 `.venv/bin/python -m pytest -q tests/test_live_policy.py tests/test_config.py tests/test_live_maintenance.py tests/test_timeline_delta.py tests/test_timeline_trigger_inputs.py`，50 项通过。变更文件 Ruff 与 `MYPYPATH=tests:tests/integration:../scripts .venv/bin/mypy src/finintel` 241 个源文件通过。
- `bash scripts/test_m1_pipeline.sh --system-budget` 1 项和 `bash scripts/test_m1_pipeline.sh --next-live-text` 17 项通过。临时 PG17 及模拟供应商，含调高超过部署旧值、调低保留已占用金额、再调高、尾窗等待及未知副作用保护。
- 独立副本执行 `bash scripts/ci_contracts.sh`、`python scripts/validate_openapi_official.py`，91 个 DTO 样本及 OAS 3.1.1 通过。工作目录含本机部署目录，静态检查要求隔离副本；未移动部署目录。
- 隔离前端执行 `pnpm api:check`、`pnpm build`、设置页定向 ESLint、`pnpm test --maxWorkers=2 src/pages/SettingsPage.test.tsx src/pages/settings/ExternalServicesPage.test.tsx src/pages/CreatorsPage.test.tsx`，44 项通过。Chrome 沙箱 `test_live_ai_browser.py` 和 `test_external_services_browser.py` 验证 320、390、768、1440 宽布局及交互。以上最终命令退出码 0。
- 发布目录 data/releases/page-budget-20261221。Worker 和 API 分别使用 --no-deps，Web 保留旧资源，切换后首次探测 404，复查首页、直播、两个设置入口及博主管理全部 200 且哈希与新入口相同。七容器健康。录制门禁四类均零，未用豁免。账本已结算记录仍为 126。无数据库迁移。回退先停新付费并复核门禁，旧版无法解析新增的预留字段，须先经兼容处理再切旧策略读取器，保留账本和历史版本。
