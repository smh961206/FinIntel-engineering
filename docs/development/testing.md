# 自动化测试及发布验收 V1.1

## 确认需求回归

用 `PYTHONPATH=backend/src:scripts backend/.venv/bin/python -m pytest -q scripts/test_task_context.py scripts/test_ui_docs.py scripts/test_adr_relations.py` 检查需求、依赖、场景与决策索引。在不含本机配置和凭据的提交快照执行 `backend/.venv/bin/python scripts/validate_final_design.py`。UI-039 核对 334 项主责、关联任务及发布依赖。UI-040～049 在相应改造中逐条留证，真实业务、跨端、恢复、外部平台和付费验收不由文档检查代替。

按 [ADR-316 分项矩阵](M1-07-delivery-316.md) 复测双平台交付、单页补救、音频包连续性、历史投影、通知、费用和双宽度阅读。评测流程与候选通过率分列。

## 测试层次
| 层 | 工具 | 数据 | 门槛 |
|---|---|---|---|
| 离线契约 | jsonschema / PyYAML / openapi-spec-validator | 现有 schemas、YAML、合成样本 | 静态检查全部通过 |
| 单元 | pytest, pytest-asyncio, Hypothesis候选 | 固定时钟、fixture、Fake provider | 核心不变量和错误分支明确断言 |
| DB集成 | pytest + disposable PG17 pgvector / Testcontainers候选 | 真实事务和迁移 | DB-01～12、并发及回滚 |
| 队列集成 | Procrastinate真实 worker / fake upstream | 多进程、kill/restart | FLOW、queue POC |
| 前端 | Vitest、Testing Library、MSW | API/SSE契约样本 | 组件状态、权限、事件与冲突 |
| 浏览器 E2E | Playwright | 本地 Fake 全链路 | UI-001～038、双主题多尺寸 |
| 故障注入 | pytest subprocess / 本地网络故障 fixture | 假直播、故障API、临时磁盘 | 无静默丢数据、未知费用对账 |
| 真实供应商 POC | 专项脚本 + 人工授权 | 合法测试账号、真实媒体、固定预算 | 按 POC 矩阵记录通过/失败/阻塞 |
| 长期运行 | Compose + 指标快照 | 5路本地合成，另做允许的真实采集 | 72h、资源/延迟/丢失区间/恢复 |

## macOS 上的本机浏览器测试

在 Codex 中先把纯构建、单元测试与本机浏览器测试分开。只有需要本机浏览器的命令才申请沙箱外运行，首次运行就申请，详见[仓库规则](../../AGENTS.md#macos-本机浏览器测试)。保留 Playwright 的 Chromium 沙箱，使用本地合成数据。

macOS 的 Codex 受限环境（`CODEX_SANDBOX=seatbelt`）会阻止 Chrome 向系统注册。Web 脚本在启动 Playwright 前检查该标记，`check_ui.sh` 在构建前检查一次，`test_douyin_identity_visit.py` 在启动本地测试服务前检查。被拦截时返回非零状态并提示 `require_escalated`，按未执行记录。新增 Web 浏览器脚本在启动前调用 `browser_preflight.require_local_browser()`。运行 `backend/.venv/bin/python -m pytest -q backend/tests/test_browser_preflight.py` 可离线验证检查逻辑，无需打开 Chrome。

## 代码与现行文档一致性

[产品全景](../product/capabilities.md)关联全部任务，一级入口与任务映射从 Web 导航校验。[接口注册清单](../architecture/api-current.md)由实际启动分支生成，更新方式见[接口索引](../architecture/api-endpoints.md#更新与核对)。改 ADR 后运行 `backend/.venv/bin/python scripts/adr_relations.py --check`。常规 CI 同时运行 [UI 分册与锚点检查](../../scripts/test_ui_docs.py)、[归档恢复用例](../../scripts/test_evidence_archive.py)和[仓库体积与冗余检查](repo-audit.md)，仅测试可达、重复及未达候选需人工复核。

常规 CI 的 `make check` 经 `make test` 运行 Web 与后端两组检查。只修改相关功能时可从仓库根目录定向执行。

1. 修改导航、直播阅读页签、提示词目录、请求阶段、编辑分区或任务分组后，执行 `pnpm --dir apps/web docs:sync`，复核[生成清单](../design/web-current.md)的差异。同步功能只写清单，现行需求、界面说明、验收条目和计划仍需逐项复核。
2. `pnpm --dir apps/web docs:check` 只读比对清单和指定的产品、界面说明。另由 `experience.test.ts` 核对实际路由、设置分区与场景表一一对应，验收编号双向一致，浅色、深色与圆角匹配设计变量，业务页面使用语义色，固定色例外须登记。另用 `pnpm --dir apps/web test PageHeader` 打开每个一级入口，核对导航状态与实际占位页。修改交互还要运行对应的组件和业务回归。
3. `(cd backend && uv run --frozen --extra browser pytest tests/test_web_current.py)` 以运行时加载的 manifest、评测权限、请求模型和任务阶段核对清单。前后端检查需同时通过。真实试用、外部调用和部署仍按各自门槛验收。
4. 任务与文档调整后，在[无本机凭据的快照](../../README.md#本地验证)中执行 `backend/.venv/bin/python scripts/validate_final_design.py`（外置虚拟环境用对应解释器的绝对路径）。检查 YAML 重复字段、归档索引、依赖、验收编号、任务映射、决策状态与文档相对路径。另在 backend 下运行 `.venv/bin/python -m pytest -q ../scripts/test_task_context.py`，核对双平台常态监控周期、离线前置与正式前置、任务摘要和拒绝重复字段。跟踪新文件时将本次新增的文档和脚本纳入快照。

改动跨模块依赖时，运行 `backend/tests/test_entrypoint_imports.py`。每个服务入口在独立解释器加载，避免测试收集阶段的导入顺序掩盖循环依赖。发布预检还需在目标镜像内按实际 Compose 启动入口和工厂加载候选源码。授权 API 使用 `finintel.entrypoints.auth_api:create_auth_app`，普通 API 使用 `finintel.main:app`。离线检查不进入应用生命周期或启动真实服务。

历史记录保留验收时的行为与时间，后续差异注明现行说明的链接。

## 缺陷回归与交付证据

按[同因排查结果](coding-standards.md#共性问题和现行说明)为每次修复安排以下回归。

1. 在原复现路径上保留能识别故障的断言。能安全复现时先在修复前验证失败，再用相同输入和断言复测修复版。原自动化用例已覆盖时保留并复跑，补齐遗漏路径。
2. 对其他受影响入口逐项验证相同规则，覆盖正常、异常和边界输入，并以反例保护合法差异。共用规则优先用参数化用例，调用方另验实际接入。没有其他同因入口时记录查过的范围和判断依据。
3. 可静态识别的问题纳入现有检查流程，新增同类入口时同步扩展。涉及多个检查程序时分别复跑原失败检查和关联检查。例如文档链接修复要同时核对文件可达和目标锚点，行号有效不能证明标题锚点有效。
4. 在任务证据中列出根因、受影响入口、修复版本、复现与回归命令、退出码和结果，区分已验证、受阻与未测。说明保留的例外、残余风险及后续核验条件。跳过、屏蔽错误或放宽断言均不得记为修复通过。

## 录制器与独立服务的发布检查

按[逐服务检查](../architecture/deployment.md#逐服务检查)核对实际目标。录制器、可能打断录制的操作和 `--verify` 仍要求四类对象清零。其他服务可在直播中独立更新。不要将独立服务的放行结果用于录制器、媒体扫描或共享资源压力测试。

离线运行 `PYTHONPATH=backend/src:scripts backend/.venv/bin/python -m pytest -q scripts/test_live_recovery_check.py scripts/test_check_closed_flv.py scripts/test_live_samples.py`。覆盖两平台原指定账号单独在播、混合账号、独立服务、间接影响、无效快照、空闲放行及分组复查。不触发真实部署。

## 直播监控限频

离线执行 `cd backend && .venv/bin/python -m pytest -q tests/test_auto_capture.py tests/test_media_cooldown.py tests/test_hls_input.py`。模拟时钟验证无期限退避、过期轮次合并和双平台的请求顺序。媒体测试覆盖首连、预取、换线、HLS 完整分片和限频写回，使用内存适配器，不接触真实平台。

通过录制保护后运行 `bash scripts/test_m1_pipeline.sh --monitor-check`。仅用临时 PG17 和模拟时钟核对双平台各自的直播及作品游标、停用重开、新进程第 89/90 秒的拒绝与放行、迟到限频与本人验证交错、另一平台隔离。这组测试也在 `--live-recovery` 内运行。作品候选 SQL 仅验证共享条件，联合接入仍按[准备矩阵](M2-preimplementation/acceptance-matrix.md)验收。

只读复核 [M1-02 自然场样本](M1-02/acceptance-20261227.md)可在仓库根目录执行 `backend/.venv/bin/python scripts/check_live_samples.py --since 2026-12-27T10:46:11+08:00`，按实际发布时刻调整带时区的下限。最多显示最近 30 行，按运行区分打开连接和首份媒体。观察中不读取媒体、不主动探测房间。退出 0 只表示查询成功。发布前另跑 `scripts/check_live_recovery.py`。

### 逐场录制基线

按[逐场表](M1-02/session-baseline-20261228.md)核对 M1-02。经授权可用 `PYTHONPATH=backend/src:scripts backend/.venv/bin/python -B scripts/check_live_samples.py --since 2026-12-26T00:00:00+08:00 --by-session` 查询，每场一行，最多 30 场并标明截断。两种模式均限本机 Compose，使用只读事务、300 毫秒锁等待和 3 秒语句时限。按领域删除清单排除已退役运行的分轨时长，闭合缺口按全场历史区间取并集。默认模式仍按运行查看首份媒体。逐场样本只覆盖已登记场次，回放和应录分母另取证。

离线执行 `PYTHONPATH=backend/src:scripts backend/.venv/bin/python -B -m pytest -q -p no:cacheprovider scripts/test_live_samples.py scripts/test_live_recovery_check.py`。Docker 调用均替换，覆盖汇总排序、未结束和无视频、部分退役、输入拒绝和脱敏。

### 关场后只读检查 FLV

在实际挂载媒体的本机仓库根目录，使用已确认未退役场次的完整发现时刻与运行序号。下列为 12 月 27 日抖音 11:08 场的历史命令，仅留作证据。该场和 12 月 26 日 B 站 21:19 场均已退役，原恢复补登与媒体复验安排已撤销。见[逐场证据](M1-02/session-baseline-20261228.md#逐场证据)。

```bash
PYTHONPATH=backend/src:scripts backend/.venv/bin/python -B scripts/check_closed_flv.py --detected-at 2026-12-27T11:08:00.127950+08:00 --run-no 1
```

仅在录制保护通过、场次已关闭且离线、运行终止、租约到期、无删除标记、挂载及解析源码一致时读取原件。先校验封存标记、分卷和整体摘要，再按在用解析器检查派生时间轴。退出 0 只说明该检查通过，不能证明音视频可解码或回放已登记。退出 1 时检查证据、截断或拒绝原因。拒绝标签序号从 1 开始，字节偏移从 0 开始，`trigger` 指触发处理的位置。退出 2 时查看参数或保护清单，退出 3 时复核目标、挂载及证据。不得据此手动改写原件或补登记。

## 直播时钟、转写和发布回归

按 [ADR-306](../adr/ADR-306.md) 复核同一运行的超长片、连续空识别、跨轨边界及总结发布并发。检查实际录制保护后再执行可能影响采集的测试。

1. 在 backend 下执行 `.venv/bin/python -m pytest -q tests/test_{recording_prefix,recording_read,input_reservation,spool_tail_recovery,deepseek_asr,coverage,summary_stage_recovery}.py`。核对长片前后原序号、未验摘要拒绝、原件预约上限、多处正跳变样本及历史计划。
2. 在根目录执行 `PYTEST_ADDOPTS="-k 'test_pause_dispatch or test_coverage_db or test_timeline or test_playback'" bash scripts/test_m1_pipeline.sh` 和 `bash scripts/test_m1_pipeline.sh --summary-requests`。使用临时 PG17，检查同窗任务、过期发布和排版并发，首次冻结仍等待文字任务。
3. 执行 `pnpm --dir apps/web test --maxWorkers=1 src/pages/live src/pages/LivePage.test.tsx PageHeader`。按本机浏览器规则执行 `apps/web/scripts/test_live_lookup.py` 与 `apps/web/scripts/test_summary_brief_browser.py`。核对暂停与恢复、字幕、任务页签、空识别定位、部分稿及减少动态。

回归 [ADR-311](../adr/ADR-311.md) 时，录制保护通过后运行 `bash scripts/test_m1_pipeline.sh --live-recovery`。临时 PG 覆盖录像续租和超时回滚、双轨同序号登记、过期分段的两种发送时点以及总结的冻结来源。共用临时库的用例应结束自己模拟的过期运行，避免影响后续对账。另跑 `pnpm --dir apps/web test TasksPage RecordingNotice taskGuidance`。六种宽度的状态切换已纳入 `apps/web/scripts/test_tasks_browser.py`，按本机浏览器规则执行。完整命令见[本次记录](M1-02/live-recovery-311.md)。

默认临时 PG 套件与 `--live-recovery` 将要求全库空闲的归档用例放到同一新容器的空白测试库。正常关场必须先验证残留直播游标触发保护，当前账号完成离线观测后再走原解码核验。禁止清除其他用例的在途状态或跳过忙碌时被保护的断言。B 站连续重连另在默认套件执行，分卷独立核对可用 `--archive-audio`。见[关场夹具与同因回归](M1-02/archive-idle-20261230.md)。

M2-01 与 M1-02 联合回归在主线录制保护通过后运行 `bash scripts/test_m1_pipeline.sh --monitor-dispatch`。使用隔离 PG17，检验双向 429、授权与账号排队后变更、重启、预取与重连。另跑[调度与验证测试](M2-01/monitor-20261230.md#可复核运行)。仍须单独验收正式作品监听和自然本人验证。

M2-01 的[分 P 复查与任务登记](M2-01/replay-20261230.md)在主线录制保护通过后单独执行 `bash scripts/test_m1_pipeline.sh --bili-replay`。使用隔离 PG17、模拟授权、合成数据和真实任务登记逻辑，验证跨连接的可见性、重放与故障回滚。未接入正式分 P 表和消费者。

## Worker 发布和自动续接

依据 [ADR-315](../adr/ADR-315.md) 和 [M1-14 分项报告](M1-14.md)，先在当前主线执行 `backend/.venv/bin/python -B scripts/check_live_recovery.py`。本批重测只由集成负责人串行执行。录制保护未通过或资源余量不明时只做轻量离线检查。

从仓库根目录执行 `bash scripts/test_m1_pipeline.sh --worker-resume`，不追加参数。入口不继承外部 PG、FinIntel 和 pytest 选择配置，仅使用本地 Docker 套接字、临时 PG17、随机回环端口、合成输入与 Fake 或 MockTransport。临时库限 1 CPU、512 MiB。SIGKILL 仅针对用例启动的子进程。空结果、跳过或失败不能通过。逐名检查包括 ASR 明确限流与未知费用、人工依据和并发重发许可，见[拒绝与重发复验](M1-03/retry-evidence-20261228.md)。证据放在本次专用的临时目录内，保留 JUnit 报告和运行时故障记录。执行 `backend/.venv/bin/python -B -m pytest -p no:cacheprovider -q scripts/test_worker_resume_entry.py` 可离线检查参数、选例、隔离、失败退出及临时库释放，无需 Docker。

另按同一门禁单独执行 `bash scripts/test_m1_pipeline.sh --worker-stream`。仅运行[三批到件、短时过载、混合费用恢复和新版受控续租](M1-14.md#三批到件与进程退出后的交接)。数据库使用全新匿名磁盘卷，随临时容器释放。保留默认同步提交，旧子进程中止后由另一进程查库复核。此入口不复跑前一套件，也不验证宿主断电、旧镜像或现役服务。

同一门禁下可单独执行 `bash scripts/test_m1_pipeline.sh --worker-window`。使用全新磁盘卷和未调整的数据库时间，耗时约 11 分钟。每 30 秒加入 6 件、最多释放 4 件，核验两个半窗持续过载、期初和新到任务均推进，停流后按原限额清空。独立入口逐名核对 [FLOW-15 长窗](M1-14.md#2026-12-30-完整过载窗口与停止流入)，默认回归不等待十分钟。

首两批联合离线回归在仓库根目录执行以下命令。排空测试会绑定临时 Unix 套接字。若沙箱禁止绑定，记录环境失败并按本机授权流程单独复测。脚本测试使用替身，不访问部署目标。

```sh
PYTHONPATH=backend/src:backend/tests:scripts backend/.venv/bin/python -B -m pytest -p no:cacheprovider -q --tb=short \
  scripts/test_worker_resume_entry.py scripts/test_worker_backlog.py \
  scripts/test_worker_bootstrap_contract.py scripts/test_worker_rollout.py \
  backend/tests/test_worker_catchup.py backend/tests/test_worker_charge_resume.py \
  backend/tests/test_worker_charge_resume_stages.py backend/tests/test_worker_control.py \
  backend/tests/test_worker_dispatch_recovery.py backend/tests/test_worker_manifest_resume.py
```

## 直播校对和语义分段

在主线运行录制保护检查，空闲时执行 `bash scripts/test_m1_pipeline.sh --audio-batches`。使用合成 PCM、临时 PG17、FFmpeg 和 HTTP Mock，按[同源分批对照](M1-03/audio-batches-20261230.md)逐一核验三种分组的整批与逐批到件。只检查请求、邻文、样本、回执和费用边界，无需平台授权或模型访问。

录制保护通过后执行 `bash scripts/test_m1_pipeline.sh --correction-isolation`。使用临时 PG17、HTTP 替身及两个独立进程验证[跨场校对、重做和实体交接](M1-03/correction-isolation-20261228.md)。

按 [ADR-304](../adr/ADR-304.md) 核对 M1-03、M1-04、M1-08 和 M3-01。未来 M2-03 复用这些约束。只在现行任务字段登记保留、暂缓和取消的状态，历史验收记录不作新待办。

1. 在 backend 下运行 `.venv/bin/python -m pytest -q tests/test_web_current.py tests/test_live_reading_schedule.py tests/test_transcript_prompt_examples.py tests/test_reading_layout.py`。检查任务计划、现行 PRD、路由、OpenAPI 来源、窗口失效和断点校验。修改策略时要同步更新测试依据和批准记录。
2. 录制保护通过后，从仓库根目录运行 `bash scripts/test_m1_pipeline.sh --summary-requests`。临时 PG17 和模拟供应商覆盖短句、零命中、零采纳、旧签名、重新校对、校时、补偿和已失效分段，核对任务冻结结果和当前覆盖率。
3. 运行 `pnpm --dir apps/web test --maxWorkers=1 TaskTrace LiveProcessing.partial transcriptGroups LiveWorkbench`。以临时构建目录设置 `FININTEL_UI_BUNDLE`，运行 `apps/web/scripts/test_live_ai_browser.py` 及 `test_task_detail_browser.py`。使用有沙箱的 Chrome 和合成接口验证桌面、窄屏、搜索、复制、来源与调用信息。
4. 真实语义质量按[评测方法](../ai/evaluation.md#pt-026-断点评测)另验。人工标注、模型输出、授权和费用证据不完整时保持待验收。
5. 按 [ADR-308](../adr/ADR-308.md)，在 backend 下运行 `.venv/bin/python -m pytest -q tests/test_{audio_boundaries,live_reading_schedule,reading_blind,reading_quality,reading_candidate,reading_layout}.py`。验证窗口首尾邻文、相同文本的不同后文、登记缺口与单轨差异。第 2 步另覆盖迟到缺口使旧排版失效、无可选点不外呼、已结算窗口不自动重发。第 3 步核对跨页和旧响应兼容。

## 双平台并发与故障恢复

按 [ADR-307](../adr/ADR-307.md) 先在仓库根目录执行 `backend/.venv/bin/python scripts/check_live_recovery.py`。通过后在 backend 运行以下本地专项。涉及真实 Unix 套接字及沙箱 Chrome，使用合成上游、离线浏览器路由和本机回环。macOS 首次启动沿用上方浏览器授权规则。

1. `.venv/bin/python -m pytest -q -s tests/test_gateway_pressure.py tests/test_gateway_capacity.py`。每轮并发 48 个资料与头像请求、16 个身份与直播请求，模拟上游延迟 2 毫秒，预热 2 轮，采样 30 轮。另测排队和在途断开、截断、扫码和一次性操作。分位数为本机观测，验收依据为响应完整、名额归还、保留关键容量及不重发。
2. `.venv/bin/python -m pytest -q tests/test_bili_read_recovery.py tests/test_douyin_identity.py tests/test_douyin_identity_visit.py tests/test_identity_recovery.py tests/test_notice_live.py`。覆盖慢关闭、取消、完整结果与明确限制、双平台并发复核和 75 秒监控巡检边界。持续退避用合成时钟，不能计入长期运行时间。
3. 关键回归已加入 `scripts/check_live_recovery.py --verify`。上线后只读核对实际挂载版本、授权检查时间、直播最近成功时间及连续失败次数。区分发布前后样本，保留持续负载和自然开播录制验收。

## 后台与前端刷新开销回归

按 [ADR-305](../adr/ADR-305.md) 新增后台任务时，检查同类轮询、共享读模型、通知入口和空闲路径，明确时限、进展判据和恢复方式。不得因游标非空推断已有处理进展。页面共享 SSE 和查询缓存，新增事件要验证相关、无关页面和隐藏页的请求次数。

1. 在 backend 下运行 `.venv/bin/pytest -q tests/test_runtime_idle.py tests/test_runtime_polling.py tests/test_live_maintenance.py tests/test_collector_idle.py tests/test_healthcheck.py ../scripts/test_runtime_baseline.py`。常规 make test 包含计数回归。Web 使用 `pnpm --dir apps/web lint` 与 `pnpm --dir apps/web exec vitest run src/sse`，覆盖重复连接、隐藏页和请求数量。
2. 运行 `backend/.venv/bin/python scripts/check_live_recovery.py` 复查录制保护后，使用 `bash scripts/test_m1_pipeline.sh --idle-runtime` 在临时 PG17 验证删除通知、共享文件、跨目录和进程中断恢复、账本保护、报告、SSE 回放与重置。此入口仅使用本机镜像及合成数据。
3. [只读基线](../architecture/observability.md)分负载采样。同一窗口内观察业务事件密度、维护次数、API 请求、CPU 及读行数。对照服务实际加载版本、通知连接、批处理权重和真实业务延迟。未复测时不得按单元测试推算上线 CPU 降幅。
4. 在 backend 下运行 `.venv/bin/python -m pytest -q tests/test_idle_maintenance.py tests/test_pipeline_observation.py tests/test_audio_dispatch_confirmation.py`。验证通知与权限撤销、时钟、分页与失败重试、清单变化、独占与混合队列，以及短探针的依赖和参数边界。重新检查录制保护后，在项目根目录运行 `bash scripts/test_m1_pipeline.sh --idle-history`，用临时 PG17 验证新开播、刚下播、关场、历史场次、录制和转写校对。
5. 以 `backend/.venv/bin/python scripts/runtime_baseline.py --samples 21 --interval 3 --cpu-time` 对照同版服务、启用账号和任务负载。分别记录 Docker 点采样、容器累计 CPU 用时、提交速率、顺序扫描，以及主 Worker 的 `history.asr.skipped`、`history.correction.skipped` 和阶段调用次数。未上报的指标按未知处理。采样中若有服务替换、计数重置或超时，另开完整窗口复测。
6. 在 backend 目录运行 `.venv/bin/python -m pytest -q tests/test_runtime_cost.py tests/test_bili_read_recovery.py tests/test_transcript_summary_plan.py ../scripts/test_runtime_baseline.py ../scripts/test_runtime_watch.py`。检查同场多次录制、确认与摘要变化、隔离请求的代理和取消释放、跨窗口重置、工作负载分类、连续告警及过期记录。监测脚本回归已加入 make test。
7. 重新检查录制保护后，在项目根目录分别运行 `bash scripts/test_m1_pipeline.sh --idle-history` 与 `bash scripts/test_m1_pipeline.sh --idle-cost`，每次调用使用独立的临时 PG17。前者验证录制与转写，后者验证排版的真实费用状态机及总结接续，供应商使用本机模拟。避免将会预置排版任务的套件与要求新鲜 Outbox 的实时取件断言串在同一个库中。

### 长场次 AI 进度

按 [ADR-320 实测记录](M1-04/ai-progress.md#长场次一秒目标复测)分别检查正确性和耗时。每次运行前执行 `backend/.venv/bin/python -B scripts/check_live_recovery.py`，门禁未通过时暂缓。以下两项各用新建的临时 PG17，禁止对业务库并发压测。

1. `bash scripts/test_m1_pipeline.sh --ai-progress` 核对同一快照、引用、任务交付、失败恢复与覆盖。
2. `bash scripts/test_m1_pipeline.sh --progress-perf` 分别生成 3,201、5,001、10,001 个任务和 1,600、2,500、5,000 条引用。每档五次串行中位与六请求同时到达的最大耗时均须低于一秒，核对每份产出。同批同场六次使用一次读取，连接峰值 1，结束后全部归还。另验任务隐藏与恢复、当前报告指针切走、失败任务、连接设置复原与响应隔离。保留首查及机器负载，禁止用合成结果推算实场耗时。
3. 在正式登录的隔离浏览器对同一场各进入五次。分开记录页面打开、点击至五阶段显示、重开请求次数与显式进度 HTTP 耗时。只降低测试标签的 CPU 速度。实场串行，禁用媒体读取，检查保护、版本和响应摘要。补做直播中、短场、终态过期及异常降级回归。

## 测试规则
- Web 默认最多并行 3 个 Vitest worker，避免本地多进程争用导致 jsdom 交互超时。保留逐文件隔离、断言及原有超时。
- 默认单元、契约、E2E 全部离线；Fake Provider 支持可编程延迟、超时、429、401、Schema错、乱序、重复事件、请求已发响应丢失及费用记录；测试使用隔离目录、临时 DB、虚拟时钟和固定 seed，不读取真实账号与付费 key。
- 实际 PostgreSQL 17/pgvector 不能用 SQLite mock 代替；验证空库、runtime extension、版本升级、锁竞争、并发预算、SSE提交顺序、恢复epoch、旧Worker fence。真实队列 POC 失败后走 ADR，不静默换框架。
- OpenAPI 3.1.1 用独立规范验证器检查，并生成 TypeScript 类型；服务运行后比较 `/openapi.json` 的路径/方法/DTO/状态、安全、媒体与 SSE 契约；动态事件 JSON Schema 单独验证。Pydantic 与 schema 语义不能只做类型比较。
- 性能统计注明硬件、并发、网络、分片、样本数、预热、P50/P95/P99、错误率及缺失数据；目标 NFR-01～07，禁止把模拟吞吐视为真实模型时延。72h 在实际完成后报告，不加速时钟冒充。
- UI E2E：1440/1024/768/390 px、深浅色、200%缩放、键盘、回看不抢焦点、SSE reset、预算等待、人工版本冲突、跨平台双来源、移动阅读。视觉快照须人工审核，禁止无条件更新 snapshot。测试报告不可包含真实凭证/完整敏感逐字稿。
- 单元覆盖率候选：总体 branch ≥80%、核心安全/预算/版本/时间口径 ≥90%，仅作回归指标，关键断言全覆盖优先。测试 skipped/xfail 要有问题ID、理由、期限；不能作为发布通过证据。

## 直播房间绑定与抖音 `web/enter` 专项

AT-039～045、UI-033～034、FLOW-17 按[绑定规格](../architecture/live-room-binding-v2.md)和[轮询实现](../../backend/src/finintel/collection/live_poll.py)分路径验收。

- 验证 B 站和抖音稳定监控周期 5 秒，另测限频冷却、本人验证、异常退避和授权租约。按账号隔离。同博主双平台同时开播可以分别录制，同账号不重复开录。
- B 站已有标准号时直接核对房间与 UID，无号时从空间解析。标准房间号之外不接受短号。验证主查询慢响应和受控补查。
- 按 ADR-058 验证自动未命中才允许手填、核验前禁止取流、身份不符拒绝、成功后锁定及并发修改冲突。
- 抖音无已核验绑定时，验证从首方资料取得数字 UID、按 UID 发现当次房间及 reflow 核验。目标归属、房间与长期标识须一致，`provider_room_id` 不写回账号。身份与候选均已通过的 reflow 可以交接媒体，不要求每次追加 enter。
- 已核验房间优先验证 `web/enter` 独立发现、慢响应并行 UID、必要的 reflow 复核、旧场拒绝和换绑。核对已跟踪房间对离线观测的补查。仅依赖 UID 判定时，完整成功响应中目标缺失或明确离线才能判 OFFLINE。异常保留 UNKNOWN 和既有绑定。验证两条路径返回冲突时的处理。
- 抖音授权页面精确产生 `/webcast/room/web/enter/` 响应；不得拦截推荐流、遥测或写接口；
  `data.data[0]`、`data.user`、`status=2`、`stream_url`、`pull_datas`、
  `live_core_sdk_data`、ORIGIN 候选和 `VCodec` 非空处理。
- ADR-026 浏览器路径验证 B站 BrowserContext API、抖音首方响应截获及页面媒体阻断；
  ADR-102 抖音受控直连另验官方路径、身份、房间、签名参数脱敏及传输租约。两条路径均验证单上游、
  匿名资源换域、逐跳公网检查与凭证隔离。不得用一条路径的结果代替另一条。
- 空响应、非 JSON、风控、`data.data` 为空、缺 `stream_url`、签名失败、平台 Schema
  变化、媒体 URL 过期时分别验证错误分类、受控回退和拒绝路径。无已核验候选不得新启 FFmpeg，断流后另验同场换线、已有媒体保留和真实缺口。
- Cookie、`msToken`、完整 query、`a_bogus`、签名媒体 URL 不出现在日志、fixture、错误
  响应和快照；固定 Cookie 或示例 `Referer` 不得进入实现。
- 自动与人工并发、旧 revision 迟到、重复任务、迁移回填、迁移 downgrade 和真实 PG
  状态约束。
- Fake Adapter 只证明本地契约；真实平台解析须另存授权证据，mock、静态 lint 和 skipped
  不能作为 AT-039～045 通过证据。

## 故障注入必测
Outbox 提交前/投递后/确认前；FFmpeg断流/kill；旧 fence 回写；付费 HTTP 发送前/发送后未知；ASR迟到；API 幂等冲突/旧 ETag；磁盘接近满；备份同时清理；SSE prune、断线、慢消费者；恢复到旧 epoch；浏览器重启后 Cookie 失效。每项记录初始状态、注入时刻、可观察副作用、恢复动作、最终DB与文件断言。

## CI 设计
本地通过 [Makefile](../../Makefile) 运行检查。未正式启用的 GitHub Actions 工作流已移除，缺少工作流目录时 `make ci-pins` 显示跳过。`make check` 执行静态检查、测试、构建和 `make contracts`。契约检查使用锁定依赖校验 OpenAPI、AI、运行时、设计与 Web 生成文件。

`make supply-chain` 检查依赖漏洞、许可证策略和 SBOM。`make release-check` 包含镜像构建、冒烟和安全检查。`make scan-images` 保留完整 SARIF 和镜像摘要，`make security-gate` 读取策略、限时例外与已审核 VEX。

原工作流中的密钥扫描、报告漂移检查、临时 PostgreSQL 17 集成测试、linux/amd64 镜像验证和隔离的 Fake Compose 测试需另行取证。完整浏览器业务流、真实平台和付费调用另行验收。

## 多 P 与跨视频系列专项

AT-046～052 的具体场景、数据库/队列/契约测试边界及“不能据此通过”的条件见
`docs/development/M2-preimplementation/acceptance-matrix.md`。预实施 OpenAPI 草案与正反
DTO 样本用 `scripts/validate_m2_preimplementation.py` 单独校验；通过只能证明提案语法
和样本一致，不能代替正式契约、真实 PG17 迁移、平台授权或模型质量评测。

## 发布 DoD
M5-04 直接依赖 P0 [M1-14](M1-14.md)。正式发布前核验 Worker 逐实例切换、自动续接、新旧任务推进和费用一致性。独立开发环境的 PG17 故障注入不能代替实际运行验收。

所有适用的 PRD AT-001～063、UI-001～038、AVAT-01～06、NFR-01～07、FLOW-01～17、POC 和 SEC/DEP 均有实际证据；失败、未知、跳过或未获得授权的能力不能宣称可用。必要能力阻塞则不能发布为完整产品；可发布明确标识的受限开发预览。部署/备份/回滚演练、安全审查、费用限制、供应链清单、锁依赖和镜像 digest 均齐备。
