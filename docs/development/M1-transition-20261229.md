# M1 收尾与 M2 交接核验

2026-12-29，北京时间。基线 [acd189ca 分支审计](branch-audit-20261229.md)。沿用 [M1-02 回放抽检](M1-02/closeout-audit-20261229.md)。本轮开发用量不可见。M1-13 统筹 UI-044 离线评测，工程页面、质量、费用和真实联验未通过。下列各项的业务验收仍归原 ID。

## M1-14 在途续接、积压和费用

AT-012、FLOW-02、FLOW-03。01:51:02 在本机用 `backend/.venv/bin/python -B scripts/worker_backlog.py snapshot --output <私有临时快照>` 取基线，01:51:50、01:58:59 和 02:01:21 用同脚本 `verify --baseline <私有临时快照>` 核对，均退出 0。旧任务、区间新任务、未完成、过期租约异常、未归属预留及 reserved、submitted、unknown 都为 0。只覆盖已建任务。00:12 后同一任务新建至少两条尝试的数量为 0。未观察到真实交接、持续追赶或过载，不能推算吞吐。

同一时段在 finintel-demo 以应用角色执行只读事务，锁等待 300 ms，语句上限 3 秒。按各表创建时间自 12 月 28 日零点起统计，usage_reservations 已结 3678、释放 2，已结缺账本 0。usage_ledger 正原币金额 3678 行，请求号为空 0，按供应商及请求号分组涉及多个预留的组数 0。不能排除不同请求号的重复业务调用。待自然在途样本逐任务关联尝试、工作流断点、同输入复用、新单进展及供应商对账。未发出排空、重发、切换或费用写入命令。

## M1-03、04 音频与时延

D09-03、04。对照[五片基线](M1-13/audio-tail-offline.md)。[候选重放](../../scripts/evaluate_audio_batches.py)只消费同一运行已封口片，按单调时钟模拟首批两片、后续最多五片。从批内第一片封口开始分别最多再等 12、24 秒，到点先处理已有片。最终清单到达时不再等下一片。已知缺口切组且重置前文指针。停顿切分、片内跳时和尾片样本保全沿用原回归。指针只表示可延续的上下文，未送模型。缺封口证明、排队和供应商延迟不计入计时器。

| 10 片连续、无停顿 | 旧首批可用 | 候选首批可用 | 旧 / 候选 ASR 输入数 |
|---|---:|---:|---:|
| 每片 6 秒 | 30 秒 | 12 秒 | 2 / 3 |
| 每片 8 秒 | 40 秒 | 16 秒 | 2 / 4 |

参数仅用于离线对照。输入数由现有 _batches 和 split_points 对照得出，不能换算为实际扣费。暂不改变 rolling、dispatch、live_hls、spool_recovery 和最终清单的五片契约。下一步对照相同语音、停顿、弱声和重连数据，核对下游校对与排版请求增量、跨批语义、音频重放幂等及旧清单恢复，再评审是否启用。

按平台和精确发现时间限定可见、已关闭、未退役、非合成单轮场次。只读核对首版非空原稿、对应首版校对与首个 transcript-reading.v1 版本。原稿和校对按版本创建时间减首份媒体收件时间及片段起点，P95 用 percentile_disc。首份阅读版本从首份媒体收件时起算。仅统计时间差，未读取正文到输出。

| 历史场次 | 非空稿 / 校对 | 首个非空片起点 | 首稿估算 | 原稿 / 校对 P95 | 首份阅读版本 |
|---|---:|---:|---:|---:|---:|
| 12 月 28 日 B 站 22:13:32 | 166 / 166 | 60.012 秒 | 31.58 秒 | 41.20 / 48.16 秒 | 123.61 秒 |
| 12 月 27 日抖音 10:54:24 | 1448 / 1448 | 13.386 秒 | 18.49 秒 | 31.69 / 33.04 秒 | 47.52 秒 |

B 站首稿估算超过 30 秒。媒体偏移可能受断流、收件和时钟差影响。落库不证明终端可读，首份阅读版本也不能代表每段延迟。首稿、持续原稿、校对、正式段落分别按有效语音至可读 15～30、15～45、30～60、45～90 秒复验。两场均使用历史策略。

## M1-03、07 首次总结

D09-12，沿用 [ADR-313](../adr/ADR-313.md)。旧版首次分章在冻结后再次检查时把 PT-026 纳入正文等待，过期租约及等待计时还会误指向排版。正式 PT-010、进度、关场文字核验和总结缺失巡检现在只等待转写与校对。保留首次派发二次检查、请求前复核、发布前锁内复核、封存与音频保护、人工基线和费用对账。排版本身继续独立追踪。离线部分报告首次建单、人工预览和历史复核显式保留等待排版，未改实时主题及历史任务重发策略。

在[原离线评测](M1-13/layout-freeze-offline.md)基础上，覆盖排版前后同摘要、同幂等键、已发布不再建单，以及原稿、锚点、校对、正文、范围或缺口变化使旧请求与发布失效。临时 PG17 的单页三阶段场景在首次分章与详述分别插入排队中的排版任务。最终重扫无新任务，HTTP 替身共 3 次调用，3 条账本，各 0.00058，断言总额及引用。多页、丢响应和恢复沿用现有回归。离线验证时未上线，后续见[首次总结本机发布](#首次总结本机发布)。回退按同一版本整体还原总结等待条件，不删除已冻结报告或重发旧任务。

## M2-01 分 P 交接

AT-046、047。将 [bili_part_intents](../../backend/src/finintel/collection/bili_part_intents.py) 接入 [refresh_bili_video](../../backend/src/finintel/collection/bili_refresh.py) 离线事务协议。锁外读取完整详情，锁内校验旧检查点、BV 和 cid 历史绑定，按快照写差异，再核对每个单元的媒体意图与任务回执，全部成功才能推进该 BV 检查点。模拟事务覆盖意图失败整批回滚、提交回执丢失重放、身份冲突、缺页及 A→B→A 媒体回归，三份快照保留三次意图，复用两份任务与两条 Outbox。

正式交接按以下顺序实施。

1. 通过平台适配器及有效授权租约复查已知 BV，核对作者、完整分页与总数。截断、乱页或失败保留旧版本，不因缺席删除历史。
2. 在正式存储适配器中按 BV 加锁，原子持久化不可变清单、稳定单元、处置记录和意图。缺指纹先解析，完整媒体发生变化才重新准备。
3. 按快照展开键防重复，按单元、完整媒体指纹、工作流与配置复核实际 Task，Outbox 同事务写入。列表游标在整页成功后单独推进，不能以单个 BV 检查点替代。
4. 临时库验证并发和崩溃重放、增 P 不重付、引用可追溯及直播优先让行，再按授权核验平台。当前只有模拟存储，无生产迁移、正式派发或真实平台访问。回退仅撤销离线协议与对应测试。

## 验证

以下均退出 0。查询及每轮临时 PG 前用主线录制保护检查，均无受保护对象。未切换任何服务，未接入付费模型。测试仅计最终版本一次。

```sh
cd backend && PYTHONPATH=src:tests:../scripts .venv/bin/python -B -m pytest -q --tb=short tests/test_{r4_audio_tail,r4_layout_freeze,bili_parts,bili_part_intents,bili_refresh,summary_*,live_reading_schedule,closeout_audit,partial_report_prompt,transcript_summary_plan,notice_live}.py ../scripts/test_evaluate_audio_batches.py  # 426
cd ..
backend/.venv/bin/python -B scripts/check_live_recovery.py --service collector && nice -n 15 bash scripts/test_m1_pipeline.sh --summary-requests  # 48
```

20 个改动 Python 文件执行 Ruff 格式检查、Ruff 检查与 mypy --follow-imports=silent。历史与当前台账分别用 check_task_consistency.py 默认模式和 --current 核对。

## 首次总结本机发布

北京时间 10:37～10:39，finintel-demo。M1-03、07 的 D09-12 修复取自 `7dba8f8b`。在 `0fa8acbf` 的运行基线上只替换 12 个源码文件。旧包摘要前缀 `3e78fd84dbe4`，五个新包均为 `52b63d842b27`。保持现有镜像、网络、凭据引用及其余挂载。M2-01 的 `1fff97a1`、离线评测脚本和工作区并行修改不进入运行包。

| 目标 | 本机验收时间 | 结果 |
|---|---|---|
| API | 10:37:20 | 无待扫码授权，独立切换后 HTTP 与数据库正常 |
| Worker | 10:37:55 | verified，已恢复接单 |
| 批处理 1 | 10:38:19 | verified，已恢复接单 |
| 批处理 2 | 10:38:43 | verified，已恢复接单 |
| Scheduler | 10:38:54 | 切换前全量保护为空，切换后健康 |

每次持发布锁核对配置链、运行源码、回退包与候选，断网只读导入目标入口。各服务切换前后运行主线 `backend/.venv/bin/python -B scripts/check_live_recovery.py --service <服务>`，均退出 0。独立 Compose 更新使用 `--no-deps --no-build --pull never`。每台消费者先用 `scripts/worker_rollout.py` 预检，绑定计划后执行 `--execute --expect-plan`，逐台排空、切换、验证积压。每次其余八实例均未变化。三份基线总任务各 18914，在途与未归属费用皆为 0，没有 pending。10:39:11 再查九实例健康，录制器 b1ca993261f4 与发布前实例、启动时间、重启次数 0 和挂载一致。Web、数据库、授权出口未切换。10:39:13 全量录制保护为空。无迁移，回退按相同门禁及切换顺序逐台核对旧包，出现新版本先重新审查。证据在本机 data/releases/d09-7dba8f8b 和 data/worker-rollout/passed-*。

M1-06、14 只读复查。ASR、Flash、Pro、共享凭据的发布与加载修订号分别为 1、2、2、1，全部一致。Pro 标记写入于 10:37:49，较晚启动的批处理实例未清空它。只查共享版本标记，不能证明每个实例对各模型的真实请求。最终未完成任务和未结预留均为 0，从 10:37:07 至复核时无新增账本记录。AT-012、FLOW-02、FLOW-03、AT-015、DB-09、AI-12、UI-014 仍待相应真实样本。未触发平台调用、密钥轮换或付费重发。

本轮命令均在 backend 下执行，下列最终结果退出 0，重叠用例不累加。

- 上文 426 项离线命令复跑通过。M1-06 的 `PYTHONPATH=src:tests:../scripts .venv/bin/python -B -m pytest -q tests/test_{managed_service_loading,managed_frozen_loading,pro_loaded_marker,deepseek_pricing}.py` 39 项通过。
- 在用包复核首次因 zsh 的路径展开异常在导入来源断言停止。改用明确相对路径，断言 finintel 来自该包并禁用 pytest 默认源码路径。`PYTHONPATH=../data/releases/d09-7dba8f8b/api/src:tests:../scripts .venv/bin/python -B -m pytest -q -o pythonpath= tests/test_{r4_layout_freeze,summary_*,live_reading_schedule,closeout_audit,partial_report_prompt,transcript_summary_plan,notice_live,managed_service_loading,managed_frozen_loading,pro_loaded_marker,deepseek_pricing}.py` 对应用例 337 项通过。未使用运行库执行测试。

## 续批等待对照

M1-03、04、13，`bb9ce1f3` 与 `5beb2999`。24 秒恰逢第五片封口，现有离线候选先处理已封口片。将续批等待上限试调为 25 秒，首批仍为两片。连续 100 片、无丢失且准时封口时，每片 6 秒从 26 批降到 21 批，每片 8 秒从 34 批降到 26 批。两者仍多于固定五片的 20 批。分片延迟 999、1000、1001 毫秒分别验证满批、超时、超时，另验缺口重置、末尾即时释放及样本不重不漏。默认值未改，不送模型。批数不代表实际请求或金额。下一步以相同语音的停顿与弱声分布核对切点、识别请求和校对上下文。

`PYTHONPATH=src:tests:../scripts .venv/bin/python -B -m pytest -q ../scripts/test_evaluate_audio_batches.py tests/test_r4_audio_tail.py --tb=short` 51 项通过，两个脚本 Ruff 和 mypy 通过。正式五片协议保持不变。
