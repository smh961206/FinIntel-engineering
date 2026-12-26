# M1-02、M1-03、M1-04 并行开发记录

> 2026-12-17 的 16 轮离线记录。下文的“当前”“后续”和未测项均指各轮当时的版本。接续开发查[实施路线](roadmap.md)和[进度](progress.yaml)。

2026-12-17，用户明确指定三项并行，M1-01 由用户单独推进。保留原任务 ID。仅本批三项使用 `offline_depends_on` 判断离线开发的前置任务，`depends_on` 继续约束正式联调和验收。POC-01、POC-04、M0-04、M0-05、M0-06 已有通过记录。M1-01 → M1-02 → M1-03 → M1-04 的正式验收顺序不变。没有新增平台或供应商权限。

| 任务 | 本轮实现与证据 | 后续工作 |
| --- | --- | --- |
| [M1-02](M1-02/README.md) | 本机 FFmpeg 合成 TS、封存批次解码、会话状态、断流区间。AT-003 部分覆盖 | 先接录制租约、进程身份检查、磁盘限额与恢复，再接正式平台守卫。AT-001/002/012/044/045 及播放器保留 |
| [M1-03](M1-03/offline.md) | 合成尾片联调、Fake ASR、乱序投影、校对保护 | 接 Task、预算、版本及 Outbox 的持久事务，验证 AT-004 |
| [M1-04](M1-04/workbench.md) | UI-005/006 部分覆盖，逐字稿与时间轴独立加载，故障时保留可用内容 | PT-003 写入事务、版本切换、真实 SSE 恢复 UI-030、下播报告 AT-005 |

## 只读接口及边界

沿用已有 OpenAPI 与生成类型。登录依赖在路由组执行。列表按发现时间倒序，时间筛选左闭右开。SSE 重建快照只取未关闭会话。录像时长为已登记视频段时长之和，未写入的 AI 状态和延迟分别保持 UNKNOWN 和 null。列表、详情与快照共用 [基础查询](../../backend/src/finintel/live_read.py)。详情额外按 content_id 汇总已登记的 live_segment.asr、live_segment.correct、timeline.delta 任务。忽略已取消任务，运行优先于等待，其次区分部分完成、失败和成功，无有效任务时保持 UNKNOWN。列表与快照不额外扫描任务。

[文档查询](../../backend/src/finintel/live_documents.py)按内容分页，逐字稿取当前校对稿或原始稿，锚点必须匹配原始版本、分 P 和区间，缺失返回 503。历史逐字稿清单未接入，传 version_id 返回 501。时间轴按内容和版本检索，取每条记录的主锚点，缺少 missing_ranges 明示清单时返回 503。未写入时间轴时返回 404。当前不生成模型主题，不注入演示会话。

[工作台路由](../../apps/web/src/pages/LivePage.tsx)使用 [请求适配器](../../apps/web/src/api/live.ts)，复用现有 live 与 documents 事件失效逻辑。验证只覆盖离线投影、接口模拟与缓存。尚未验证实际 PG17 表权限和数据、SSE 持久事件重放、真实浏览器、平台、付费模型及五路端到端。

## 联合检查

| 位置 | 命令 | 结果 |
| --- | --- | --- |
| backend | `.venv/bin/pytest -q -m 'not integration'` | 退出 0，200 通过、46 未选，Starlette TestClient 弃用警告 |
| backend | `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy`，范围为 recording、transcription、live_read.py、live_documents.py、main.py、ai/providers.py、runtime/snapshot.py 和 test_recording*、test_transcription* | 修正测试中的组合断言后均退出 0，14 文件 |
| apps/web | `pnpm build`、`pnpm lint` | 均退出 0，存在构建产物超过 500 kB 的提示 |
| apps/web | `pnpm test`、`pnpm exec vitest run --maxWorkers=2` | 新增 SSE 用例后默认并发有一次退出 1，M1-01 授权按钮未及时找到。降并发复测退出 0，78 通过，默认并发再次复测也退出 0，78 通过。未修改授权代码 |
| 仓库根 | `backend/.venv/bin/python scripts/validate_runtime_contracts.py` | 退出 0，仅离线契约检查 |

仓库根执行 `backend/.venv/bin/python scripts/validate_final_design.py` 退出 1。任务依赖和进度检查已通过，后续 ADR 索引检查未识别 ADR-051、ADR-052 的带说明状态。两者属于 M1-01，本批保留原文。

没有迁移或部署。回退时同步撤回本批前端路由和组件、后台只读路由、快照、Fake ASR 补充、录制与转写模块及对应测试和任务记录。保留并行的 M1-01 工作。

## 第二轮 · 录制与增量发布联调

2026-12-17。沿用原依赖，三项仍为进行中。下列结果更新首轮记录。工作流边界见 [ADR-054 提案](../adr/ADR-054.md)。

- [录制监管](M1-02/supervisor.md)在本机 FFmpeg 合成流上验证。同场再次确认开播后切换 run，保留 5 秒缺口。媒体与进程状态由 PG17 记录。
- [音频投递](../../backend/src/finintel/recording/dispatch.py)按已提交清单核对运行、文件大小与 SHA-256，每五片一组，尾批保留实际样本数。首次把视频关键帧作为音频起点时，32 秒用例出现 30080 与 30064 毫秒重叠，退出 1。改用 FFprobe 音频 PTS 与实际累计样本数互校，偏差超过 1 毫秒拒绝该批。按 [WAV 摘要封存](../../backend/src/finintel/live_media.py)，同批复投复用媒体与任务。损坏文件拒绝补投。尚未自动扫描崩溃遗留批次。
- [持久 ASR](M1-03/persistence.md)接入 [Worker](../../backend/src/finintel/entrypoints/worker.py)。在临时 PG 中，尾片先完成，首批通过 Outbox 和 Procrastinate 消费，重复执行拒绝。预算等待和费用未知时保护仍在。过期 fence 拒绝，另一次在写入结果后注入异常，确认文档、事件、分片和 hold 释放一起回滚，再用有效尝试发布。
- [时间轴](M1-04/incremental.md)通过 [生成适配](../../backend/src/finintel/timeline/generation.py)读取同场锚点、连续水位和最近五条基线主题，使用既有 PT-003、AgentRuntime 和 Fake 预算。联调样本显式给定模型输出，APPEND 经真实任务队列发布，EXTEND 生成第二版，旧基线被拒绝。ASGI 查询确认当前版两个锚点、历史版一个。未验证模型理解质量。人工构造各阶段触发，未接生产 DAG、真实平台或收费服务。

| 命令 | 结果 |
| --- | --- |
| 仓库根 `bash scripts/test_m1_pipeline.sh` | 最终退出 0，7 项集成通过。独立临时 PG 17.12，现有 Alembic 迁移至 m101_0003、82 张业务表、Procrastinate 3.12.0，使用应用角色，结束停止临时容器 |
| backend 下 `.venv/bin/pytest -q -m 'not integration' --tb=short` | 退出 0，212 通过、53 未选，含上方另跑的 7 项，另 46 项集成未执行。Starlette TestClient 弃用提示 |
| backend 下 `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy` | 均退出 0。范围为 src/finintel 下的 live_documents.py、live_media.py、recording、timeline、transcription、entrypoints/worker.py、runtime/service.py、runtime/worker.py，以及 test_timeline_delta.py、test_recording_supervisor.py、integration 下的 live_fixture.py、test_asr_persistence.py、test_timeline.py、test_live_pipeline.py，共 24 文件 |

下一项离线工作为 M1-02 滚动封存与崩溃恢复。另两条线可以继续接入音频补投、校对和实体识别后触发增量任务。无新增迁移或部署，回退步骤见 ADR-054。

仓库根 `backend/.venv/bin/python scripts/validate_runtime_contracts.py` 退出 0。另运行 `backend/.venv/bin/python scripts/validate_final_design.py` 退出 1，依赖及进度检查通过后，ADR 索引检查未识别 M1-01 的 ADR-051、052、053 状态。本批未修改这些条目。

## 第三轮 · 录制期间补投、校对和迟到修订

2026-12-17。三项均维持 in_progress，正式门槛与审核范围见 [ADR-054](../adr/ADR-054.md)。

- M1-02 对应 AT-002、003、012 的部分场景。[滚动封存](M1-02/rolling.md)在 50 秒合成输入尚未结束时登记完整批次。[联调测试](../../backend/tests/integration/test_live_pipeline.py)模拟 WAV 已提交、ASR 入队前抛出异常。[恢复扫描](../../backend/src/finintel/recording/recovery.py)在录制中补出首个任务，正常结束后验证恢复终点，重复扫描仍只有首批和尾批两个任务。未模拟真实断电或容器重启。
- M1-03 对应 AT-004 部分场景。[校对与配额](M1-03/correction.md)覆盖满额延迟、新尝试准入、原稿保留与人工版本保护。首次 PG 测试退出 1，8 项通过、2 项校对失败。补齐顶层分片引用，将单样本回放限制为单轮后复测通过。Worker 在 Fake 配置下每秒分页检查已登记的合成录制，单页最多 8 个运行。尚未自动触发校对和实体任务。
- M1-04 对应 AT-005、UI-030 部分场景。[时间轴修订](M1-04/revision.md)验证校对和实体基线、迟到回填及旧版保留。[事件协调器](../../apps/web/src/sse/SseCoordinator.tsx)对已关闭连接检查会话后续接，事件号不一致、跳号或应用异常时重建快照，快照不可用时 3 秒后重试。[直播页组件测试](../../apps/web/src/pages/LivePage.test.tsx)以模拟 EventSource 验证断线时保留校对稿、重复事件去重、从 11 续接和跳号后从快照 14 恢复。未做真实浏览器、代理或长连接压力测试。

| 执行位置与命令 | 最终结果 |
| --- | --- |
| 根目录 `bash scripts/test_m1_pipeline.sh` | 退出 0，临时 PG17.12 与 Procrastinate，10 项通过 |
| backend 下 `.venv/bin/pytest -q -m 'not integration' --tb=short` | 退出 0，219 项通过，56 项未选，其中上述 10 项单独运行。Starlette 弃用提示 |
| backend 下 `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy` | 退出 0，34 文件。第二轮模块范围加本轮新增文件，单测范围为 test_recording*、test_timeline*、test_correction*，集成范围增加 test_correction.py |
| apps/web 下 `pnpm typecheck`、`pnpm lint`、`pnpm build`、`pnpm exec vitest run --maxWorkers=2` | 均退出 0，12 个测试文件共 79 项通过。构建有大于 500 kB 的分包提示 |
| 根目录 `backend/.venv/bin/python scripts/validate_runtime_contracts.py`、`git diff --check` | 退出 0，仅静态检查 |
| 根目录 `backend/.venv/bin/python scripts/validate_final_design.py` | 退出 1，依赖检查通过，ADR 索引解析仍未识别 M1-01 的 ADR-051、052、053 |

未新增迁移或生产部署。回退前先暂停扫描与派发、核对在途任务和媒体保护，再按 ADR-054 回退后端，前端可独立回退。下一项可离线验证异常退出后已封存前缀与未登记尾片的对账，另可并行验证终态媒体释放与修订任务幂等触发。

## 第四轮 · 异常退出、媒体保护与局部修订

2026-12-17。三项仍为 in_progress，正式依赖和审核边界见 [ADR-054](../adr/ADR-054.md)。[Worker](../../backend/src/finintel/entrypoints/worker.py) 在队列连接可用期间运行[独立维护循环](../../backend/src/finintel/live_maintenance.py)。录制对账、音频补投和保护核查各有独立游标，每页结束等待一秒。单个阶段的异常不阻塞其余阶段，日志仅含阶段和异常类型。退出时取消并等待子任务，随后关闭数据库。

| 任务 | 本轮验证 | 未覆盖 |
| --- | --- | --- |
| [M1-02 异常退出对账](M1-02/reconcile.md) | AT-003、012 部分场景。租约过期后拒绝音频补投和接管。持锁或篡改 TS 时保留待核验状态，恢复正确摘要后确认 30 秒前缀并保留第六片。正常合成流另验证维护循环启动后补投尾批 | 测试进程持锁模拟存活子进程。未实际断电、重建容器或修复 MKV |
| [M1-03 终态保护](M1-03/holds.md) | BR-09、AT-004 部分场景。相同输入发布成功后，并发扫描合计释放两条冗余保护。保留未知费用、重试等待、其他序号及备份保护 | 未删除文件，未验证真实账单和人工对账 |
| [M1-04 修订触发](M1-04/trigger.md) | AI-06、FLOW-05 部分场景。注入匹配样本后发现校对变更，随后实体变化触发第二轮发布，并发扫描复用任务。无样本时不运行此扫描 | 未启动生产 DAG、真实模型或下播报告。旧版缺少摘要时仅检测校对变化 |

| 命令 | 最终结果 |
| --- | --- |
| 根目录 `bash scripts/test_m1_pipeline.sh` | 退出 0。临时 PG 17.12，13 项通过，含新增的 test_recording_reconcile、test_asr_holds、test_timeline_trigger |
| backend 下 `.venv/bin/pytest -q -m 'not integration' --tb=short` | 退出 0。225 项通过，59 项未选，其中 13 项单独运行，46 项集成未执行。Starlette 弃用提示 |
| backend 下 `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy` | 均退出 0。44 文件，沿用第三轮范围，增加 live_maintenance.py、录制对账、保护核查、修订触发及其单测、集成测试 |
| 根目录 `backend/.venv/bin/python scripts/validate_runtime_contracts.py`、`git diff --check` | 均退出 0，仅静态检查 |
| 根目录 `backend/.venv/bin/python scripts/validate_final_design.py` | 退出 1。依赖及进度检查通过，ADR 索引仍未识别 M1-01 的 ADR-051、052、053 |

无新增数据库迁移和部署。回退前停止维护循环和新派发，核查已释放保护、未完成任务和未确认费用，保留已发布的版本及录制文件，按 ADR-054 同步回退。下一步可用本地合成流验证监管进程被强制终止时的锁交接，再验证对账后重新调度与跨窗口修订。

## 第五轮 · 监管器强制退出、对账后重发和跨窗口修订

2026-12-17。三项维持 in_progress，离线范围和回退约束见 [ADR-054](../adr/ADR-054.md)。

| 任务 | 本轮证据 | 保留边界 |
| --- | --- | --- |
| [M1-02 监管器故障注入](M1-02/crash.md) | AT-003、AT-012 部分覆盖。真实 FFmpeg 读取合成流，测试专属监管子进程收到 SIGKILL。继承锁阻止接管，EOF 后确认封存前缀，同场新 run 递增 fence 并记录指定的 5 秒缺口 | 租约到期由临时库加速，未做整机断电、容器重建及真实平台验证 |
| [M1-03 单次重发](M1-03/reschedule.md) | BR-09、AT-004 部分覆盖。未知费用先独立对账，核验批准、账本、任务版本、媒体和保护。[运行时](../../backend/src/finintel/runtime/service.py)阻止普通重试及暂停绕过，同时批准只产生一个新代次和一条确认事件。重发保留原账本 | 仅限 Fake 的已失败尝试。未验证真实供应商、LOST 和人工界面 |
| [M1-04 跨窗口修订](M1-04/windows.md) | AI-06、FLOW-05 部分覆盖。普通版本和缺少实体摘要的旧版均用六个主题测试，先处理五个，再按新基线重新冻结最后一个。旧样本失效，旧版不变，补齐锚点在新版本记录 | 样本由离线宿主显式提供。单锚点超过五个关联主题须复核。未验真实生成及下播报告 |

| 命令 | 最终结果 |
| --- | --- |
| 根目录 `bash scripts/test_m1_pipeline.sh` | 退出 0。临时 PG 17.12，17 项通过，新增 test_recording_crash、test_asr_reschedule、test_timeline_windows 的两种版本 |
| backend 下 `.venv/bin/pytest -q -m 'not integration' --tb=short` | 退出 0，228 项通过，63 项未选，其中 17 项单独运行，46 项集成未执行。Starlette 弃用提示 |
| backend 下 `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy` | 均退出 0。第四轮检查范围加 transcription/reschedule.py、test_reschedule_inputs.py、test_window_inputs.py 和上述三个集成文件，共 50 文件 |
| 根目录 `backend/.venv/bin/python scripts/validate_runtime_contracts.py`、`git diff --check` | 均退出 0，仅静态检查 |
| 根目录 `backend/.venv/bin/python scripts/validate_final_design.py` | 退出 1。依赖与进度检查通过，索引校验未识别 M1-01 的 ADR-051、052、053 |

未新增迁移、公开 API 或部署。回退前暂停派发，核对待重发任务、对账凭据和含新增字段的修订任务，保留已发布版本、历史账本与媒体保护。下一步可离线演练未登记尾片对账、LOST 尝试恢复和下播时覆盖率统计。

## 第六轮 · 录像尾片、ASR 丢失尝试和下播部分报告

2026-12-17。M1-02、03、04 保持 in_progress，约束和审核范围见 [ADR-054](../adr/ADR-054.md)。

| 任务 | 本轮证据 | 未验收项 |
| --- | --- | --- |
| [M1-02 录像补登](M1-02/tail.md) | AT-003、012 部分覆盖。8 秒及 80 秒合成输入分别验证完整清单和滚动前缀的补登。摘要被修改时拒绝恢复，重复对账只登记一次 | 未做缺少可信摘要的尾片修复、容器重建和真实断电 |
| [M1-03 LOST 恢复](M1-03/lost.md) | AT-004、BR-09 部分覆盖。验证认领后未发送、已预留、已提交、已结算四个丢失位置。可安全撤回的预留释放后允许重试，未知费用需对账并明确批准。已结算未发布保留待核验 | 未接真实供应商、已结算响应恢复和操作界面 |
| [M1-04 覆盖率](M1-04/coverage.md)与[部分报告](M1-04/partial-report.md) | AT-005 部分覆盖。单分 P 区间去重、缺口分层、未知范围、校对来源。PT-010 离线摘录验证等待时限、预算阻断、重复提交、过期写入回滚、历史版本与人工保护 | 显式离线触发，未实现生产下播 DAG、最终核验和索引 |

| 命令 | 最终结果 |
| --- | --- |
| 根目录 `bash scripts/test_m1_pipeline.sh` | 临时 PG 17.12，扩展测试时曾因测试引用不存在的 DomainEvent.id 退出 1，25 项通过、1 项失败。更正为 event_id 并加入迟到缺口用例后退出 0，27 项通过 |
| backend 下 `.venv/bin/pytest -q -m 'not integration' --tb=short` | 退出 0，233 项通过，73 项未选，其中 27 项单独运行，另 46 项集成未执行。Starlette 弃用提示 |
| backend 下 `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy` | 均退出 0。第五轮范围加 runtime/recovery.py、recording/tail.py、transcription/lost.py、timeline 下 coverage.py 和 partial_report.py、单测 test_tail_inputs 与 test_coverage、集成 test_recording_tail、test_asr_lost、test_coverage_db 和 test_partial_report，共 61 文件 |
| 根目录 `backend/.venv/bin/python scripts/validate_runtime_contracts.py`、`bash -n scripts/test_m1_pipeline.sh`、`git diff --check` | 均退出 0，仅静态检查 |
| 根目录 `backend/.venv/bin/python scripts/validate_final_design.py` | 退出 1，依赖和进度检查通过，索引仍未识别 M1-01 的 ADR-051、052、053 |

无新增迁移或生产部署。回退前停止录制与新任务，核对待提交的录像清单、在途尝试和费用预留，保留已登记媒体、持久保护、账本及版本。下一步可并行验证异常尾片的只读诊断、ASR 已结算响应的持久化恢复，以及下播等待窗口到期后按覆盖变化调度报告。

## 第七轮 · 录像诊断、已结算响应重放和报告自动调度

2026-12-17。三项仍为 in_progress。仅本地合成场次和 Fake，审核范围见 [ADR-054](../adr/ADR-054.md)。

| 任务 | 本轮实现与验证 | 未验收项 |
| --- | --- | --- |
| [M1-02 只读诊断](M1-02/diagnostics.md) | AT-003、012 部分覆盖。录制中返回待核验，已结束运行按规范文件逐项复核。CLI 验证完整、同长度篡改和无对应运行三个退出码，诊断后保留损坏样本原状 | 未做解码、自动修复、真实断电或跨主机验证 |
| [M1-03 已结算重放](M1-03/checkpoint.md) | BR-09、AT-004 部分覆盖。费用提交前失联保留待核验，提交后原运行尚未标为已验证时也能恢复。反复失联后仅本地重放，断言未再次调用识别、只有一笔报告账本且原始响应一致。缺失或篡改检查点时保持媒体保护 | 仅限租约丢失，缺少可信证据的旧账本及真实响应待人工核查 |
| [M1-04 自动调度](M1-04/schedule.md) | AT-005 部分覆盖。等待时限、并发扫描、预算阻断、同一输入去重和新增缺口修订。接入 [维护循环](../../backend/src/finintel/live_maintenance.py) | 未实现正式报告、索引或生产下播 DAG |

[跨模块测试](../../backend/tests/integration/test_live_closeout.py)使用 8 秒本地 FFmpeg 合成流。通过独立进程执行诊断命令，在临时库模拟已确认下播并缩短等待，维护循环分别发现音频和报告任务，测试通过 TaskWorker 驱动执行，验证结果为带有原文和覆盖时长的 PARTIAL_SUCCESS。没有启动生产服务。

| 命令 | 结果 |
| --- | --- |
| 根目录 `bash scripts/test_m1_pipeline.sh` | 首次退出 1，33 项通过、重复失联用例失败。纠正恢复扫描未传入恢复标志导致原尝试被拒绝的问题，复测 34 项通过。再增加结算前后两个失联用例，最终临时 PG 17.12 退出 0，36 项通过 |
| backend 下 `.venv/bin/pytest -q -m 'not integration' --tb=short` | 退出 0，236 项通过，82 项未选，其中 36 项单独运行，46 项集成未执行。Starlette 弃用提示 |
| backend 下 `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy` | 均退出 0，共 70 文件。第六轮范围加 entrypoints/diagnose_tail.py、recording/diagnostics.py、transcription/checkpoint.py、timeline/schedule.py、test_tail_diagnostics.py 和集成测试 test_recording_diagnostics、test_asr_checkpoint、test_report_schedule、test_live_closeout |
| 根目录 `backend/.venv/bin/python scripts/validate_runtime_contracts.py`、`bash -n scripts/test_m1_pipeline.sh`、`git diff --check` | 均退出 0，仅静态检查 |
| 根目录 `backend/.venv/bin/python scripts/validate_final_design.py` | 退出 1。依赖和进度检查通过，ADR 索引仍未识别 M1-01 的 ADR-051、052、053 |

无新增迁移、公开 API 或部署。回退前停止维护循环、派发和领取，逐项核对待发布的检查点和费用，避免旧 Worker 重发。保留原始响应、媒体保护、账本和历史报告。下一步可离线推进录像可解码性检测、缺证任务的只读核查清单和部分报告的索引衔接。

## 第八轮 · 合成录像解码、ASR 只读核查与部分报告文本索引

2026-12-17。三项继续保持 in_progress。工作流范围见 [ADR-054 提案](../adr/ADR-054.md)，生产启用待审核。

- [M1-02](M1-02/decode.md) 补充 AT-003、AT-012。recording/diagnostics.py 和 entrypoints/diagnose_tail.py 增加可选解码。合成录制通过摘要检查后验证音视频，损坏且摘要不符的文件跳过解码。
- [M1-03](M1-03/review.md) 补充 AT-004。transcription/review.py、checkpoint.py 和 entrypoints/review_asr.py 共用检查点核验，分页核查未知费用、保护和本地重放条件。test_asr_lost 还检查了命令退出码和输出字段。
- [M1-04](M1-04/index.md) 补充 AT-005。timeline/report_index.py、live_maintenance.py、entrypoints/worker.py 和 runtime/service.py 接入独立索引扫描与发布。test_live_closeout 覆盖从合成录像到报告分块和原文引用的链路。单版本建任务失败留待重扫，其他版本继续。

| 命令 | 实测结果 |
| --- | --- |
| backend 下 `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy` | 第七轮范围新增 review_asr.py、review.py、report_index.py、test_tail_decode.py、test_index_inputs.py、test_asr_review.py、test_report_index.py。新增测试曾触发 PT018，拆分断言后 77 文件均退出 0 |
| backend 下 `.venv/bin/pytest -q -m 'not integration' --tb=short` | 退出 0，244 项通过，84 项未选。Starlette 弃用警告 |
| 根目录 `bash scripts/test_m1_pipeline.sh` | 退出 0，临时 PG 17.12 共 38 项通过，其余 46 项集成未执行 |
| 根目录 `backend/.venv/bin/python scripts/validate_runtime_contracts.py`、`bash -n scripts/test_m1_pipeline.sh`、`git diff --check` | 退出 0，仅静态检查 |
| 根目录 `backend/.venv/bin/python scripts/validate_final_design.py` | 退出 1，任务依赖检查通过，第 97 行仍未识别 M1-01 的 ADR-051、052、053 |

未触及 M1-01，未测真实平台、付费 ASR、长时压力和混合检索。无新增迁移或公开 API。回退前停止索引扫描和派发，核查在途任务，同步回退 Worker 与命令入口，保留历史分块、报告、媒体和账本。下一轮可离线验证录像定位抽检、ASR 异常与证据关联、部分报告命中结果到原始分片的回溯。

## 第九轮 · 录像定位抽检、ASR 任务证据和报告命中回溯

2026-12-17。三项仍为 in_progress。范围见 [ADR-054 提案](../adr/ADR-054.md)。本轮只读入口均限定合成或 Fake 数据。

- [M1-02](M1-02/seek.md) 补充 CAP-06、UI-006。recording/diagnostics.py 和 entrypoints/diagnose_tail.py 支持按片内视频显示时间抽检。8 秒合成录像在 1000 毫秒获得帧，9000 毫秒返回无帧，字节检查仍为 MATCH。
- [M1-03](M1-03/evidence.md) 补充 AT-004、DB-05。transcription/evidence.py、review.py 和 entrypoints/review_asr.py 关联任务证据。test_asr_lost.py 验证未确认费用的清单项和详情指向同一失联尝试与预留，保留媒体保护。
- [M1-04](M1-04/trace.md) 补充 AT-005。timeline/report_trace.py 和 entrypoints/trace_report.py 回溯当前摘录。test_live_closeout.py 验证命中版本与原报告一致、音频标识与 ASR 输入一致、无命中与不可用返回不同退出码。三条命令共用 tests/integration/live_cli.py 检查输出和退出码。

| 命令 | 结果 |
| --- | --- |
| backend 下 `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy` | 退出 0，85 文件。第八轮范围新增 evidence.py、report_trace.py、trace_report.py、test_tail_seek.py、test_trace_cli.py、live_cli.py、test_asr_evidence.py、test_report_trace.py |
| backend 下 `.venv/bin/pytest -q -m 'not integration' --tb=short` | 退出 0，254 项通过，86 项未选，Starlette 弃用警告 |
| 根目录 `bash scripts/test_m1_pipeline.sh` | 退出 0，临时 PG 17.12 共 40 项通过，其余 46 项集成未运行 |
| 根目录 `backend/.venv/bin/python scripts/validate_runtime_contracts.py`、`bash -n scripts/test_m1_pipeline.sh`、`git diff --check` | 均退出 0，仅静态检查 |
| 根目录 `backend/.venv/bin/python scripts/validate_final_design.py` | 退出 1，任务依赖检查通过，第 97 行仍未识别 M1-01 的 ADR-051、052、053 |

无新增迁移、公开 API 或部署。回退只需同步撤下新增命令选项、查询模块和调用方，保留原始媒体、账本和分块。未验证真实平台、付费识别、长场次性能与浏览器播放。下一步可用合成样本核对音视频跨片偏移映射、对账前后证据变化和原始媒体不可用时的回溯提示。

## 第十轮 · 跨片映射、费用对账核查与音频不可用提示

2026-12-17。三项保持 in_progress。更新 [ADR-054 提案](../adr/ADR-054.md) 和 [进度证据](progress.yaml)，限合成场次与 Fake 供应商。

- [M1-02](M1-02/mapping.md) 补充 CAP-06、AT-003 和 UI-006。recording/mapping.py 按会话区间核对同一次录制的音视频分片。test_video_mapping.py 以 70 秒 FFmpeg 合成流实测跨两个 MKV 的音频，映射在封存边界接续。添加相交的断流缺口后返回 GAP 和空列表。清单偏移不能直接传给首帧抽检。
- [M1-03](M1-03/evidence.md) 补充 AT-004、DB-05。transcription/review.py 和 evidence.py 核查一次性重发批准。test_asr_evidence.py、test_asr_lost.py 验证跨任务账本拒绝、未知费用到已对账再到获批的变化。领取后批准消失，历史对账证据保留，新尝试使用独立账本。
- [M1-04](M1-04/trace.md) 补充 AT-005、UI-006。timeline/report_trace.py、trace_audio.py 和 entrypoints/trace_report.py 在报告命中时返回音频状态及录像映射。live_cli.py、test_report_trace.py、test_live_closeout.py 覆盖未配置目录、核验成功、损坏、缺失、过期与保护等情形。查询命中与媒体可用性分开判读。

| 命令 | 结果 |
| --- | --- |
| backend 下 `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy` | 各退出 0，89 文件。第九轮范围新增 mapping.py、trace_audio.py、test_recording_mapping.py、test_video_mapping.py |
| backend 下 `.venv/bin/pytest -q -m 'not integration' --tb=short` | 退出 0，261 项通过，88 项未选，Starlette 弃用警告 |
| 根目录 `bash scripts/test_m1_pipeline.sh` | 退出 0，临时 PG 17.12 共 42 项通过，另 46 项集成未运行 |
| 根目录 `backend/.venv/bin/python scripts/validate_runtime_contracts.py`、`bash -n scripts/test_m1_pipeline.sh`、`git diff --check` | 均退出 0，仅静态检查 |
| 根目录 `backend/.venv/bin/python scripts/validate_final_design.py` | 退出 1，依赖与进度检查通过，第 97 行仍未识别 M1-01 的 ADR-051、052、053 |

无新增迁移、公开 API 或部署。回退时同步撤下只读映射、核查字段及命令调用方，保留原始分片、索引与费用记录。未测试真实平台、付费 ASR、浏览器播放及长时负载。下一步可离线验证录像文件与清单一致性、重复批准并发竞争、关联视频不可用时的引用提示。

## 第十一轮 · B 站状态观测、校对补投与工作台引用回看

2026-12-17。三项保持 in_progress。工作流边界见 [ADR-054 提案](../adr/ADR-054.md)。

- [M1-02](M1-02/bili.md) 补充 AT-001、AT-044 的前置检查。recording/bili.py、monitor.py 验证 B 站合成状态响应、授权租约及账号快照。test_recording_bili.py 和 test_bili_monitor.py 覆盖错主播、房间变更、监控停用和租约失效。正式授权网关未放行 getRoomPlayInfo，未发出平台请求、创建真实场次或启动真实录制。
- [M1-03](M1-03/schedule.md) 补充 AT-004、FLOW-04。transcription/schedule.py 和 live_maintenance.py 接入显式校对样本，默认关闭。test_live_maintenance.py、test_correction_schedule.py 和 test_live_closeout.py 验证无样本不触发、并发补投去重、迟到校对后部分报告升版并重建索引。新版仍指向同一原稿和锚点。未调用真实供应商，未接实体编排。
- [M1-04](M1-04/revisit.md) 补充 UI-005、UI-006、UI-030。LiveWorkbench.tsx 与 LiveWorkbench.test.tsx 支持按主题引用切换已加载文字。分页或修订不主动滚动。未验证浏览器实际布局、媒体播放和真实推送。

| 命令 | 结果 |
| --- | --- |
| backend 下 `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy` | 均退出 0，95 文件。第十轮范围新增 bili.py、monitor.py、transcription/schedule.py、test_recording_bili.py、test_bili_monitor.py、test_correction_schedule.py |
| backend 下 `.venv/bin/pytest -q -m 'not integration' --tb=short` | 退出 0，283 项通过，90 项未选，Starlette 弃用提示 |
| 根目录 `bash scripts/test_m1_pipeline.sh` | 退出 0，临时 PG 17.12 共 44 项通过，余下 46 项集成未运行 |
| apps/web 下 `node_modules/.bin/vitest run src/pages/live/LiveWorkbench.test.tsx src/pages/LivePage.test.tsx` | 调整重复样本文字后退出 0，9 项通过。tsc、ESLint、Prettier 均退出 0，命令见回看记录 |
| 根目录 `bash -n scripts/test_m1_pipeline.sh`、`git diff --check` | 均退出 0 |
| 根目录 `backend/.venv/bin/python scripts/validate_runtime_contracts.py` | 退出 1，第 23 行将 /auth-sessions/{session_id}/handoff 的路径级 parameters 列表当作操作读取 |
| 根目录 `backend/.venv/bin/python scripts/validate_final_design.py` | 退出 1，依赖与进度检查通过，第 97 行未识别 ADR-051、052、053 的状态格式 |

未变更 M1-01、网关、公开 API 或数据库结构。回退前撤下注入的校对样本，核对在途校对任务，再回退扫描、状态采样和工作台组件，保留已发布版本。下一步可用离线样本验证 B 站媒体候选有效期、校对至实体引用交接、回看跨页定位。

## 第十二轮 · 媒体候选复核、校对稿实体关联与跨页回看

2026-12-17。三项保持 in_progress。工作流边界见 [ADR-054 提案](../adr/ADR-054.md)。

- [M1-02](M1-02/candidates.md) 补充 AT-044。recording/candidates.py、bili.py、monitor.py 复用一次合成响应，区分直播状态与媒体有效性，在租约及绑定复核后再次过滤到期项。test_recording_candidates.py、test_recording_bili.py 和 test_bili_monitor.py 检查过期、无期限、异常响应、绑定变更和结果脱敏。未改授权网关，未使用真实账号，未获取真实媒体地址。
- [M1-03](M1-03/entity.md) 补充 FLOW-04 和 FLOW-05 的版本交接。transcription/entity.py、entrypoints/worker.py、runtime/service.py 和 live_maintenance.py 接入仅显式样本触发的实体关联任务。test_live_maintenance.py、test_entity_bridge.py 和 test_live_closeout.py 验证默认关闭、拒绝通用重跑、已知实体与校对版本关联、时间轴输入摘要变化且原稿锚点和校对版本保持一致。未验证自动实体识别和真实模型。
- [M1-04](M1-04/cross-page.md) 补充 UI-005、UI-006 和 UI-030。LivePage.tsx、LiveWorkbench.tsx 与对应测试覆盖每次最多 5 页、停止、迟到和版本切换。未实测浏览器布局与媒体跳转。

| 命令 | 结果 |
| --- | --- |
| backend 下 `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy` | 首轮 Ruff 报默认值构造和导入排序，改用默认工厂并整理导入后均退出 0，共 99 文件。第十一轮范围新增 candidates.py、entity.py、test_recording_candidates.py、test_entity_bridge.py |
| backend 下 `.venv/bin/pytest -q -m 'not integration' --tb=short` | 退出 0，306 项通过，91 项未选，有 Starlette 弃用提示 |
| 根目录 `bash scripts/test_m1_pipeline.sh` | 退出 0，临时 PG 17.12 共 45 项通过，余下 46 项集成未运行 |
| apps/web 下 `node_modules/.bin/vitest run src/pages/live/LiveWorkbench.test.tsx src/pages/LivePage.test.tsx` | 退出 0，15 项通过。tsc、ESLint 和 Prettier 最终均退出 0，详见跨页回看记录 |
| 根目录 `bash -n scripts/test_m1_pipeline.sh`、`git diff --check` | 均退出 0 |
| 根目录 `backend/.venv/bin/python scripts/validate_runtime_contracts.py` | 退出 1，第 23 行仍将授权接口路径级 parameters 列表当作操作读取 |
| 根目录 `backend/.venv/bin/python scripts/validate_final_design.py` | 退出 1，依赖与进度检查通过，第 97 行仍未识别 ADR-051、052、053 的状态格式 |

无新增数据库迁移、公开 API 或部署。回退前停用实体样本扫描，核查在途任务，再同步回退 Worker 注册、调用方和工作台，保留已发布关联与历史版本。下一步可离线验证媒体候选到启动前的二次校验、实体变化触发局部时间轴修订、跨页定位的浏览器回归。

## 第十三轮 · 录制启动复核、局部时间轴修订与浏览器回看

2026-12-17。三项仍为 in_progress。范围与恢复时钟见 [ADR-054 提案](../adr/ADR-054.md)。

- [M1-02](M1-02/preflight.md) 补充 AT-044。recording/bili.py、monitor.py、preflight.py、bili_capture.py、supervisor.py 在两次观测之间取得录制租约。test_recording_preflight.py 和 test_bili_start.py 检查场次不符、候选过期、下播、换绑和状态变化。有效租约内拒绝启动时未创建 FFmpeg 子进程或媒体目录，随后可用合成 TS 成功录制。
- [M1-03～04](M1-03/entity-revision.md) 补充 FLOW-04、FLOW-05。timeline/trigger.py、generation.py、persistence.py 在扫描、生成和发布中排除已归档或归并的内容。test_entity_revision.py 验证合成实体任务改变摘要后仅修订受影响主题，旧样本失效，未受影响的主题键与摘要保持不变。
- [M1-04](M1-04/browser-lookup.md) 补充 UI-005、UI-006。apps/web/scripts/test_live_lookup.py 以独立沙箱 Chrome 和合成请求实测跨页定位与手动停止后的迟到响应。
- runtime/recovery.py、service.py 和 test_asr_checkpoint.py 修正立即重投的时间依据。首轮 ASR 重放两项失败，分别返回 stale_generation 和 not_available，原代码复测可通过。发现恢复和重新入队写入宿主时间，领取比较数据库时钟。改用数据库时钟，并直接核对已锁定的尝试。新增调度进程快一分钟的回归条件。首次运行未记录实际时差，不能确认唯一成因。

| 命令 | 结果 |
| --- | --- |
| backend 下 `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy` | 补齐类型收窄，修正断言、轮询与变量引用后均退出 0。104 文件，第十二轮范围增加 preflight.py、bili_capture.py、test_recording_preflight.py、test_bili_start.py、test_entity_revision.py |
| backend 下 `.venv/bin/pytest -q -m 'not integration' --tb=short` | 退出 0，315 项通过，93 项未选，Starlette 弃用提示 |
| 根目录 `bash scripts/test_m1_pipeline.sh` | 临时 PG 17.12 首轮退出 1，45 通过、2 失败。时钟修复前复测 47 通过，修复及加入时差条件后最终退出 0，47 项通过 |
| 单独复用上述临时容器初始化，在 backend 执行 `python -m pytest -q --tb=short -m integration tests/integration/test_runtime_integration.py -k 'lease_recovery_fences or business_retry_pause_cancel or outbox_crash_windows or unknown_effect_cannot or queue_waiting_does_not'` | 退出 0，5 项通过。上述 93 项集成中共 52 项执行，41 项未执行 |
| backend 下 `uv run --offline --frozen --extra browser --isolated python ../apps/web/scripts/test_live_lookup.py` | 默认浏览器缓存不匹配，首次退出 1。切换本地 Chrome 并保留沙箱后退出 0，两种场景通过。脚本 Ruff、格式、mypy 退出 0 |
| 根目录 `bash -n scripts/test_m1_pipeline.sh`、`git diff --check` | 均退出 0 |
| 根目录 `backend/.venv/bin/python scripts/validate_runtime_contracts.py`、`backend/.venv/bin/python scripts/validate_final_design.py` | 均退出 1，授权接口路径级参数解析和 ADR-051～053 状态识别问题仍在。进度与依赖检查通过 |

无新增迁移、公开 API 或部署。回退前停止新增启动和派发，核对在途录制、重投代次和时间轴修订，再同步回退监管入口、运行时与修订检查。保留录制、任务、原始证据和版本。未测试真实平台、付费模型、移动端回看或媒体播放。下一步可离线验证录制复核期间租约被接管、实体修订与人工编辑竞争、移动端跨页回看。

## 第十四轮 · 租约接管、人工稿保护与移动端回看

2026-12-18。M1-02～04 保持 in_progress。依据 [ADR-054 提案](../adr/ADR-054.md)。

- [M1-02](M1-02/preflight.md) 补充 AT-044、CAP-03。recording/preflight.py 将最后一次数据库复核放在异步授权查询后。test_recording_preflight.py 和 test_bili_start.py 模拟授权等待时录制租约过期或更换持有者，旧代不能启动进程或覆盖新代。
- [M1-03](M1-03/entity.md) 补充 D-24、FLOW-04。transcription/correction.py 与 test_entity_bridge.py 验证原稿归档、人工另存后迟到实体关联拒绝发布，旧样本不能自动补投。
- [M1-03～04](M1-03/entity-revision.md) 补充 FLOW-05。timeline/persistence.py 和 test_entity_revision.py 保证同摘要的人工时间轴不能被自动任务作为成功结果复用。检查历史版本与事件未变化。
- [M1-04](M1-04/mobile-lookup.md) 补充 UI-005、UI-006。apps/web/scripts/test_live_lookup.py 增加触摸视口、遮挡、溢出和实际屏幕位置断言。LiveWorkbench.tsx 为定位提示预留高度，修复迟到响应挤动逐字稿的问题。

| 命令 | 结果 |
| --- | --- |
| backend 下 `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy` | 第十三轮后端范围 104 文件，均退出 0 |
| backend 下 `.venv/bin/pytest -q -m 'not integration' --tb=short` | 退出 0，319 项通过，97 项未选，有 Starlette 弃用提示 |
| 根目录 `bash scripts/test_m1_pipeline.sh` | 退出 0，临时 PG 17.12 共 51 项通过，其余 46 项集成未运行 |
| apps/web 下 `node_modules/.bin/vitest run src/pages/live/LiveWorkbench.test.tsx src/pages/LivePage.test.tsx` | 退出 0，15 项通过。tsc、ESLint 和 Prettier 均退出 0 |
| backend 下 `uv run --offline --frozen --extra browser --isolated python ../apps/web/scripts/test_live_lookup.py` | 加严屏幕位置断言后退出 1，修正提示样式后退出 0，桌面和两种模拟触摸视口共 6 项通过。脚本 Ruff、格式和 mypy 最终均退出 0 |
| 根目录 `bash -n scripts/test_m1_pipeline.sh`、`git diff --check` | 均退出 0 |
| 根目录 `backend/.venv/bin/python scripts/validate_runtime_contracts.py`、`backend/.venv/bin/python scripts/validate_final_design.py` | 均退出 1，授权接口的路径级 parameters 与 ADR-051～053 的状态格式仍无法解析。任务进度和依赖检查通过 |

没有新增迁移、公开 API 或部署。回退前暂停合成录制和样本扫描，复核在途运行、任务和当前人工版本，保留录制、历史版本与实体关联。最终复核至进程启动之间仍有竞态窗口。未验收真实平台、付费供应商、手机真机或媒体播放。下一步可离线验证启动后首个心跳前租约失效、人工稿撤回后的修订资格、工作台断线恢复时的回看位置。

## 第十五轮 · 短录制结束复核、归档稿隔离与回看位置恢复

2026-12-18。依据 ADR-054 提案及现有离线范围，沿用 M1-02～04 的正式依赖。三个任务保持 in_progress。

- **M1-02（CAP-03）**。在 `recording/supervisor.py` 中，合成 FFmpeg 退出且磁盘检查完成后，先以原票据续租，再生成最终清单。短录制可能没有周期心跳。`test_recording_crash.py` 在进程登记后、供给合成流前使租约失效，原实现会留下 manifest.json。修复后不再写入该清单，继承锁释放，过期运行保留给对账。复核和文件写入仍非原子操作，最终摘要登记及发布仍须校验租约。
- **M1-03～04（D-24、FLOW-04/05）**。`timeline/revision.py` 读取输入时复核原稿归属、类型、有效状态和当前版本，发布时同步锁定原稿。校对稿也须有效。`test_entity_bridge.py` 验证归档原稿或校对稿后读取和发布复核均失败，事务回滚后实体快照保持一致。`test_coverage_db.py` 验证人工校对稿归档后阻止下播覆盖统计，恢复后与原有结果一致。未新增人工撤回接口。
- **M1-04（UI-005、UI-006）**。`LiveWorkbench.tsx` 在 DOM 更新前记录首个可见分片及其相对面板的偏移，更新后仅对仍存在的同一节点补偿位移。切换搜索、返回实时或分片消失时不猜测位置。`LivePage.test.tsx` 模拟断线后事件缺口，前文增高 48 像素时原偏移从 -12 变为 36，修复后保持 -12。`apps/web/scripts/test_live_lookup.py` 拦截本地 Chrome 请求，关闭原生滚动锚定，使用浏览器 EventSource 接收合成 stream.reset，确认三页重载后分片 51 的位置误差不超过 1 像素。

| 离线验证命令 | 结果 |
| --- | --- |
| 根目录 `bash scripts/test_m1_pipeline.sh` | 修复前退出 1，50 通过、2 失败。修复后及收紧异常断言后均退出 0，临时 PG17 各 52 项通过 |
| apps/web 下 `node_modules/.bin/vitest run LivePage -t 断线`、`node_modules/.bin/vitest run LivePage LiveWorkbench` | 修复前单测退出 1，修复后两文件共 16 项退出 0 |
| backend 下 `uv run --offline --frozen --extra browser --isolated python ../apps/web/scripts/test_live_lookup.py` | 退出 0，1440×900、390×844、320×640 各 2 项通过 |
| backend 下 `.venv/bin/ruff check`、`.venv/bin/ruff format --check` 对本次 6 个 Python 文件，`uv run --offline --isolated --frozen --extra browser mypy ../apps/web/scripts/test_live_lookup.py` | 修正测试断言及格式后全部退出 0 |
| fbc4509 加本轮 8 个代码与测试文件的独立快照中 `UV_OFFLINE=1 npm_config_offline=true make check` | 退出 0，后端 360 项通过，99 项集成跳过，其中 52 项另由临时库脚本覆盖。前端 109 项通过。静态检查、构建、契约及设计检查通过。未包含并行的 M1-01 工作区变更 |

无迁移、公开接口变更或部署。回退时停止合成录制及时间轴样本任务后恢复对应代码，保留媒体、版本及关联。未测真实账号、付费模型、手机真机、播放器或长期运行。后续可离线验证生成最终摘要期间租约接管、修订任务执行中归档后发布被拒、快照重建时回看分片消失的提示。

## 第十六轮 · 摘要期间租约失效、归档后拒绝修订与回看分片缺失

2026-12-18。基于 dc72ba6 及第十五轮未提交工作继续验证。M1-01 已按[双平台验收范围](M1-01/acceptance-20261218.md)通过，M1-02 的正式任务依赖已满足。沿用 ADR-054 提案的合成输入、Fake 模型和临时数据库范围。M1-02～04 仍在进行中。

- **M1-02（CAP-03）**。`recording/supervisor.py` 将媒体摘要计算和清单写入分开。摘要完成后先用原票据复核租约，再写清单，文件 I/O 不持有数据库事务。`test_recording_crash.py` 在 MKV 摘要期间使租约过期。相同博主的第二次启动受本机锁阻止。过期运行未写最终清单，也未登记视频段。对账将该无前缀的短录制标为失败，新代随后能正常封存。复核至写文件间仍有时间窗口，数据库仍以租约内登记的摘要为准。
- **M1-03～04（D-24、FLOW-04/05）**。`timeline/trigger.py`、`generation.py` 和 `persistence.py` 同步检查目标时间轴的有效状态，发布锁定时重读数据库，避免把归档目标作为新建或幂等命中。`test_entity_revision.py` 在完成 Fake 生成后，分别归档输入校对稿和目标时间轴，验证旧结果不能提交，事件和版本指针未变化，重复扫描不投递，重新准备也拒绝。恢复后继续验证人工版本优先。没有新增归档接口。
- **M1-04（UI-005、UI-006）**。`LiveWorkbench.tsx` 使用首个可见分片的 ID 判断原行是否消失。缺失时保留回看模式并提示，不按时间猜测替代行。原行恢复、选择新位置、搜索或返回末尾会结束提示。`LiveWorkbench.test.tsx` 覆盖同时间的替代分片、空列表及恢复后原行在视口外消失。`apps/web/scripts/test_live_lookup.py` 第二次发送合成 stream.reset 并移除回看行，验证提示和返回操作。

| 命令 | 结果 |
| --- | --- |
| `PYTEST_ADDOPTS="-k 'expiry_during_digest or entity_revision'" bash scripts/test_m1_pipeline.sh` | 先退出 1，复现过期清单残留、归档时间轴仍可发布。修复后退出 0，2 项通过 |
| `bash scripts/test_m1_pipeline.sh` | 增加生成准备断言后退出 0，一次性 PG17 中 53 项通过 |
| apps/web 下 `node_modules/.bin/vitest run LiveWorkbench -t 快照缺少`、`node_modules/.bin/vitest run LiveWorkbench LivePage` | 修复前退出 1，修复后退出 0，两文件 17 项通过 |
| backend 下 `uv run --offline --frozen --extra browser --isolated python ../apps/web/scripts/test_live_lookup.py` | 首次误将补载计数期望设为 0，退出 1。改为验证跨页增加 50 段、移除后剩 49 段，退出 0。独立快照复跑 6 项通过。仅模拟触摸，无真机验收 |
| backend 下 `.venv/bin/ruff check`、`.venv/bin/ruff format --check` 对本轮及前轮共 10 个 Python 文件，`uv run --offline --frozen --extra browser --isolated mypy ../apps/web/scripts/test_live_lookup.py` | 修复格式及类型引用后均退出 0 |
| 独立源码快照中 `UV_OFFLINE=1 npm_config_offline=true make check` | 退出 0。后端 360 项、前端 111 项通过。默认跳过 100 项集成，其中 53 项另以临时库执行，47 项未执行。静态检查、构建、契约和设计检查通过，62 份 ADR 与任务依赖一致 |

无迁移、公开接口或部署改动。回退时先停止合成录制和修订扫描，核对在途清单与任务，再回退代码并保留历史数据。未验证真实平台、付费模型、真实设备与长时负载。下一步可离线验证清单落盘后摘要登记前中断的恢复、多锚点中非目标稿件归档时的修订资格，以及回看分片跨页恢复时的手动重新定位。
