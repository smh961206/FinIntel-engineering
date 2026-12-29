# 五场直播质量交付记录

2026-12-29，依据 [ADR-331](../../adr/ADR-331.md)。主责 M3-01（AT-011），关联 M1-03（AT-004）、M1-04、M1-07（AT-005、UI-038）、M1-14（AT-012）。本机 finintel-demo，时间均为北京时间。

已交付 5 份新报告，3 份有模型概览和详述，2 份为标注汇编。[五场结果](#报告与费用)及[账本汇总](#五场最终验收)记录实际占用。未继续派单。

## 本轮最终发布与部署

用户在 16:47 结束新增评测和草稿，范围收敛为发布、部署、历史五场重算。最后一单 `703a9ded` 已于变更前发出，正常结清。新直播自然样本不在本轮验收范围。下文 15:37 前的快照仅供追溯。

| 本机正式版本 | 发布时间 | 审核依据及范围 |
|---|---|---|
| 校对 PT-025 V5，1.0.4 | 15:36:32 | `f2add756` 保留“恒科”简称，未衡量纠错召回率 |
| 分段 PT-026 V7，1.0.6 | 16:25:37 | `c65e6449`、`c6daf04b`、`40c5c749` 修正“这种。编排”“还是。有用”“生。活”误断 |
| 时间轴 PT-003 V13，1.3.8 | 16:49:04 | `9763a192` 保留收益目标、可承受回撤和否认推荐高风险的原意，压缩无关诗词。另一数字样本未通过。V14 无双侧合格记录，不发布 |
| 整场 PT-010 V36，1.3.13 | 16:50:08 | `703a9ded` 晚场概览保留年份、不加杠杆、问句不代表劝买及回撤风险。详述两单旧版失败，未用作发布证据 |

通过管理中心服务逐笔核对 `check_release_evidence`、内容摘要、当前授权、版本条件与费用，在同一事务发布和记录 `prompt.published`。发布版本以数据库审计为准，仓库模板可含后续草稿。未丢弃历史版本。评测从 15:00 起按正式任务关联运行、预留与账本，36 单有 18 单双侧成功，58 笔已结。供应商回报 1.28284888 元，两笔用户逐项批准的超时上限核账 0.31316800 元，合计占用 1.59601688 元，未知预留 0。校对、分段与时间轴共 0.38774440 元，整场 1.20827248 元。无重发超时单，未动上一轮隔离占款。评测剩余不抵扣重算。

按 [ADR-331](../../adr/ADR-331.md) 本次授权，`7f23e7a1` 对批处理 1 指定两笔外部失败单独归档，`4ad226b02148` 保留 `release_passed=false`，原任务失败状态不变。未修改一般交接门槛。主线合入 `be46657a`，历史选窗在 `eb5e0c18` 与直播相同，短间隔可桥接，超过 30 秒分窗，媒体缺口仍完整保留。两次均基于实际挂载增量部署，批处理 1、批处理 2、实时 Worker 顺次排空、切换、核对积压和费用。16:52:42 的实例依次为 `42e3171a7b74`、`789e5e0150f9`、`7e30d9a7d6ea`。可查本机 `data/releases/live-quality-{be46657a,eb5e0c18}/*.verified.json`。三台当时的源码摘要前缀均为 `110758db80ba`。每次主线 `scripts/check_live_recovery.py --service` 通过，其余八个实例保持不变。录制器 `a28314ac2600` 启动时间与挂载未变，重启 0。API 与 Web 保留前序已部署的兼容入口。无数据库迁移，不发布录制器或 Scheduler。回退前停止本批派单、核对费用并排空，提示词用原发布版创建回退版本，服务按各自回退包及正常门禁逐个执行。

本轮后端增量在 backend 使用项目锁定环境，Ruff、mypy、`scripts/validate_ai_contracts.py` 通过。设置 `PYTHONPATH=src:tests` 后运行下列 pytest 命令，依次 457、87、69 项通过，范围有重合。最后一组含 1、30000、30001 毫秒间隔和重复引用。部署前另测交接和只读审查脚本。16:55:53 三台服务核验后，五场在正式 Worker 用只读事务复查已发布三层模板、阶段授权、原文与当前版本和每阶段首单计划，20 项通过。该检查不调用模型。

```sh
python -B -m pytest -q tests/test_quality*.py tests/test_*maintenance*.py tests/test_{summary_stage_recovery,provider_review_cap,transcript_summary_plan,real_correction,reading_layout,correction_inputs,live_reading_schedule,summary_numbers,summary_profiles,pt010_context,upstream_evidence,live_evidence}.py tests/test_live_window*.py tests/test_timeline*.py tests/test_final_timeline*.py tests/test_analysis*.py tests/test_prompt_review*.py --tb=short
python -B -m pytest -q tests/test_{summary_profiles,summary_numbers,summary_attribution,prompt_governance,live_evidence,pt010_context,prompt_release_evidence,ai_prompts}.py --tb=short
python -B -m pytest -q tests/test_quality*.py tests/test_live_window*.py tests/test_timeline*.py tests/test_final_timeline*.py --tb=short
```

## 历史五场重算

限定批次 `88ffb254-8fa5-43fa-a7f9-93ad92787362`，只处理下表五场的 3875 条非空原稿。按校对、分段、时间轴、整场顺序逐单串行。按正式高峰上限预留，含失败和修复总计不得超过 5 元。原有原稿、人工修改和历史版本保持可回溯。四场抖音的原始覆盖不完整，保留已有缺口。

16:55 完成只读预检，之后由用户要求立即执行。使用本机托管的正式 Flash 路由，逐笔核对任务、所属账号、当前权限、三层提示词、调用与费用。校对及分段新版本和当前文稿逐项比对。时间轴仅在末窗验证逐条引用、顺序和冻结版本后切换。整场用 `published_summary` 从当前版本回读，核对正文、引用、采用稿、缺口、旧版本和原文摘要。没有重新执行语音识别。

- B 站首窗 `8a356e90` 将“沪深300日线、月线”误判成 300 日或 300 月。`aa5651eb` 修正共享数字检查，完整复核已结算原答及全部 50 条引用，单独留凭据，不重发，不改初次失败。校对 `0f26b833` 横跨 18 点价格边界，0.003612 元按保守估算计入，不能当作已证实的实际扣款。
- 28 日晚场第 3 窗 `4132b023` 漏 8 条、错 1 条，原答不合格。用户审核后，`7df1721e` 仅对本批后续时间轴使用短编号。逐条还原、严格验全。该窗补生成 `d0b3e8b6` 花费 0.00816492 元，仍不合格，`cc85077d` 以带标注的原文摘录保留 50 条引用。其余同类窗口每个最多补生成一次，摘录不另行调用模型。原任务、失败状态和费用分别保留。
- 两次修复均在批处理 1、批处理 2 和实时 Worker 逐实例通过交接，凭据为 `data/releases/live-quality-{aa5651eb,7df1721e}/*.verified.json`。沿用前述保护和回退方式，无结构迁移。两组增量相关文件 Ruff、mypy 通过。在 backend 设置 `PYTHONPATH=src:tests`，下列回归分别通过 280、272 项，包含重复覆盖。

```sh
python -B -m pytest -q tests/test_quality*.py tests/test_{summary_numbers,live_evidence,upstream_evidence,summary_stage_recovery,review_window_snapshot}.py tests/test_analysis*.py tests/test_live_window*.py tests/test_final_timeline*.py --tb=short
python -B -m pytest -q tests/test_quality*.py tests/test_{live_evidence,upstream_evidence,review_window_snapshot,timeline_excerpt_recovery,live_window_summary,summary_stage_recovery}.py tests/test_analysis*.py tests/test_prompt_review_source.py --tb=short
```

- 28 日晚场首笔分章 `4b33701c` 漏引 51 条，自动修复后仍有数字无法核验，0.05697456 元已入账，保留失败。用户审核后，主线 `61bf6041` 仅以剩余四场本批已发布的时间轴组织章节。复核时间轴与逐窗凭据、采用稿和引用顺序。原时间轴摘录或数字不合格的分章只保留标注原文。概览和详述按正式 V36 执行。某步不合格时先查实账本，禁止重发，按已验内容和有引用的原文汇编并标明来源。Ruff、mypy 通过，`PYTHONPATH=src:tests python -B -m pytest -q tests/test_quality*.py tests/test_{summary_stage_recovery,summary_profiles,summary_numbers,transcript_summary_plan,pt010_context}.py tests/test_analysis*.py tests/test_final_timeline*.py tests/test_live_window*.py --tb=short` 通过 246 项。
- 19:20 至 19:21:51，三台 Worker 依次切换到 `61bf6041`。批处理 1、批处理 2 和实时 Worker 依次为 `8519010f8243`、`bc57555be7ff`、`ea8c1ebcec4e`，源码摘要前缀均为 `9793b1bca259`。本机 `data/releases/live-quality-61bf6041/*.verified.json` 三份交接凭据均为 `post=0`，每次切换前后保护对象为空，其余八实例未变。API、Web 已由并行设置中心发布保留兼容入口，本次不重复切换。无迁移。回退时先停止本批新派单，按前述排空保护回到 `7df1721e` 的逐实例包，旧包不能接续新分章请求。
- 19:37:30，27 日午场第 587 条校对结清后，全账号检查发现申明辉抖音监控 `UNKNOWN`，上次已知状态为离线，暂缓发单。查库确认未结束会话、录制、有效租约和实时队列均为空。19:39:41 依主线独立 Worker 检查从第 588 条接续。只对已关场历史文本逐笔派单，监控未知时另核实当前会话、录制、租约、上次已知状态和实时队列。未解除录制器保护，未改监控或媒体，未切换服务。
- 27 日午场第 1219 条校对 `72b1b929` 遇到网络异常，供应商回执缺失。用户单独批准后，`reconcile_live_unknown --task-id 72b1b929-6917-4aae-8a3f-ebb1ad1e1c94 --apply --evidence …` 仅核账一笔，未重排。预留 `dbf57f18` 对应 `09894c59-d0ed-48f6-b6ed-a99387f788ee`，按上限 0.022928 元计入本批，实际扣费未知。原任务保留 FAILED。主线 `4520e53f` 限定相同场次、片段、原文、校对基线、三层提示词、托管路由、核账及独立审批。新任务 `74c05af4` 只允许一次模型调用，审计 `live.quality_correction_retry_approved` 指向同一账本。Ruff、mypy 通过，`PYTHONPATH=src:tests python -B -m pytest -q tests/test_quality*.py tests/test_real_correction*.py tests/test_{correction_inputs,reading_layout,live_reading_schedule,upstream_evidence}.py --tb=short` 通过 104 项。两台批处理只消费 `batch_analysis`，本次只更新消费 `realtime_analysis` 的实时 Worker。19:59:11 实例 `9e9768aeb3f0`、摘要前缀 `64d161530a0d`，见 `data/releases/live-quality-4520e53f/worker.verified.json`。其余 8 个实例未变，回退包指向 `61bf6041`，回退前须先按原门禁排空及核实补单状态。

- 第 1219 条补校对 `74c05af4` 经重新授权与账本核验后单次成功，供应商回报 0.00044016 元。新版本 `3dbeb7cb`，不把原失败重记为通过。

- 第 1230 条 `29ca08be` 在 20:02:01 请求，180 秒后没有回执。用户另行审核后仅核账 `bb30ae76`，账本 `4c3060d8-c5f6-4ba0-9408-7701c14081e3` 计 0.02291000 元预留上限，未重排原单。补校对 `f9a9393b` 单次通过，供应商回报 0.00044016 元，新版本 `a4794ec2`。主线 `212148a8` 限制同场后续最多两条校对按同一审核办法办理，单笔不超过 0.025 元，禁止自动改账。Ruff、mypy 及同组 106 项定向回归通过。20:17:59 按相同门禁仅切换实时 Worker 到 `5a550497367d`、摘要前缀 `c7010a185b22`，见 `data/releases/live-quality-212148a8/worker.verified.json`。回退指向 `4520e53f`，不在新任务待执行时使用旧版。

- 校对全部通过，后续两笔校对备用许可未使用。27 日午场分段第 48 窗（第 1 部分内部索引 53）原任务 `89a475fa` 遇到 `CHAT_PROTOCOL_ERROR`，未获有效回执。仅对预留 `a32a1415` 按用户批准的上限 0.03205800 元核账，账本 `7d3b7aff`。原失败保留。同场后续最多两笔原始分段异常可各自在 0.04 元内核账并补一次，每笔单独留审计，补单失败即停。校对许可不跨段使用。
- 主线 `b18998fc` 按分段原单、冻结材料、已核账凭据及一次授权创建唯一补单，禁用该补单的自动修复。Ruff、mypy 通过。在 backend 执行 `PYTHONPATH=src:tests python -B -m pytest -q tests/test_quality*.py tests/test_real_correction*.py tests/test_reading_layout*.py tests/test_{correction_inputs,live_reading_schedule,upstream_evidence}.py --tb=short`，107 项通过。20:37:48 仅切换实时 Worker 到 `04b025fbb1c5`，源码摘要前缀 `bbcd8a305254`，见 `data/releases/live-quality-b18998fc/worker.verified.json`。切换前后四类保护对象均为空，其余 8 个实例保持不变。回退指向 `212148a8`，先核账、排空并复核录制保护。无数据库迁移。

- 20:39:47，第 48 窗补单 `18d26137` 一次调用成功，供应商回报 0.00080260 元。新分段版本 `84bf1415`。原文、基线、当前正式版本、配置、费用与补单审计一致。

- 分段后续授权第 1 笔为第 101 窗 `e40101d8`，HTTP 异常未获有效回执。预留 `2d8f63e3` 按 0.03228400 元核账，账本 `ac80ab0a`。20:43:17 补单 `bc60e85d` 一次通过，新版本 `c3cefb9e`，供应商回报 0.00081560 元。原任务未重排，原始失败及补单审计分别保留。

- 并行 M1-05 发布 `m105-verify-15c98867` 切换实时 Worker 时，宿主调度在第 192 窗派单后退出。原单 `d993b640` 已成功，单笔回执 0.00098660 元，版本 `4bcee0b9`。对照运行包，仅录制模块 3 个文件有变化。核实新实例 `6b0074df3143` 交接回执、分段代码与原账本后，从第 193 窗 `018b2b23` 接续。确认版本 `ab94a124`，未重发第 192 窗，未使用分段异常补单次数。

- 分段后续授权第 2 笔为第 203 窗 `affb59d9`，HTTP 异常未获有效回执。预留 `f825bd91` 按 0.03184400 元核账，账本 `5db94827`。20:50:08 补单 `17597864` 一次通过，新版本 `3a33d92d`，供应商回报 0.00080960 元。分段补单授权已用完，原任务均未重排。

- 第 237 窗 `7e70fce4` 未取得 HTTP 有效回执，按用户新批准的办法以预留 `13320574` 上限 0.03298800 元核账，账本 `39af83be`，未重排。主线 `9c02a6b0` 仅在同场剩余分段范围内允许之后最多两笔异常逐单审核。Ruff、mypy 和同组 110 项定向回归通过。20:59:09 按前述交接门禁仅更新实时 Worker 的 `quality_correction_retry.py`。实例 `bb6ad7f688ed`，源码摘要前缀 `a3ee36b5a6f9`，回执 `data/releases/live-quality-9c02a6b0/worker.verified.json`。保留并行发布的录制模块，回退包指向 `m105-verify-15c98867`。保护对象为零，其余八个实例未变。20:59:40 补单 `4fc832ba` 一次通过，新版本 `dde78ac3`，用量回报 0.00107460 元。

- 第 282 窗 `3bba9cb5` 是第 237 窗之后的第一笔 HTTP 异常，预留 `3cd8464b` 按 0.03135400 元核账，账本 `f4c81d31`。21:02:40 补单 `00194d93` 一次通过，版本 `a8b5cfd5`，用量回报 0.00074160 元。第 283 窗原单正常通过。21:02:42 五场全部 3875 条非空校对和 776 个分段版本核实完成，累计占用 4.41004376 元。没有动用剩余分段授权。

- 27 日午场时间轴第 18 窗 `5ae29b3b` 首答未满足单窗单主题，已结 0.00833992 元。仅修复请求 `ff1c3c08` 未获回执，按用户批准的 0.10745200 元上限核账，账本 `f9f8b95f`。21:11:41 任务 `ce0a58ee` 保留 46 条带引用原文，无新调用。原失败保留。核账后累计 4.63922576 元，用户确认余下新增最多 0.360774 元，包括以后新出现的未回执按上限逐笔入账。临近 5 元时用更严格的 4.99999976 元作为批次上界。
- 主线 `4e59474f` 处理已核账时间轴失败的摘录，后续 20 窗的单次输出不超 1280 tokens。21:11:09 按独立发布门禁切换实时 Worker 到 `bcc402a9252d`，摘要前缀 `8f6050f2e192`。21:13:27 验证时间轴 V53 `4014ce5a` 继承 V52，38 个已关闭窗口按原序覆盖 1448 条校对稿，累计 4.77838064 元。
- 主线 `79f17b5d` 为末场增加整场预算校验和无外呼标注汇编。21:16:15、21:16:43 依次更新批处理 1、2 为 `5afc5458674f`、`6e760d9b1fa6`，源码摘要前缀均为 `e8bc9f16ebf1`。见本机 `data/releases/live-quality-{4e59474f,79f17b5d}/*.verified.json`。逐台排空、切换和接单复查通过，每次录制保护四项为空，其余八实例未变。回退前先停止本批派单，核实终态和费用，按原门禁逐台切换。实时与批处理的回退包分别为 `9c02a6b0` 和 `61bf6041`，不用于接收本批新单。无迁移。
- 后两次增量的 Ruff、mypy 通过。在 backend 设置 `PYTHONPATH=src:tests`，下列两组测试分别为 242、257 项通过，范围重叠。

```sh
python -B -m pytest -q tests/test_quality*.py tests/test_{provider_review_cap,live_evidence,summary_stage_recovery,transcript_summary_plan}.py tests/test_live_window*.py tests/test_analysis*.py --tb=short
python -B -m pytest -q tests/test_quality*.py tests/test_{summary_stage_recovery,summary_profiles,summary_numbers,transcript_summary_plan,pt010_context}.py tests/test_analysis*.py tests/test_final_timeline*.py tests/test_live_window*.py --tb=short
```

### 报告与费用

| 场次 | 校对条数 | 分段窗 | 时间轴版本与窗口 | 报告版本与回读 | 费用（元） |
|---|---:|---:|---|---|---:|
| [申明辉 B 站 28 日 22:13](http://127.0.0.1:8080/live/832deed5-5633-4e7c-8d42-5ab04e4ee6d4) | 166 | 28 | V6 `57aa5dc0`，4 窗 | V2 `00f56029`，9 节、166 条引用 | 0.43235176 |
| [李大霄抖音 27 日午](http://127.0.0.1:8080/live/697109fc-55e0-4ec5-b614-9951675a2ceb) | 1448 | 283 | V53 `4014ce5a`，38 窗，摘录第 15、18 窗 | V2 `8a8562a1`，标注汇编，42 节、1448 条引用 | 1.69295376 |
| [李大霄抖音 28 日午](http://127.0.0.1:8080/live/747c087f-2fcd-453d-a248-8a53de5fe85c) | 665 | 134 | V30 `23941103`，23 窗，摘录第 2、3 窗 | V2 `6b5e2e65`，20 节、665 条引用 | 0.75925468 |
| [李大霄抖音 28 日晚](http://127.0.0.1:8080/live/43c0548f-8b9e-49ce-baac-6be31e3c2aa6) | 626 | 124 | V27 `224d98a1`，20 窗，摘录第 3 窗 | V3 `28317861`，21 节、626 条引用 | 0.96513420 |
| [李大霄抖音 29 日午](http://127.0.0.1:8080/live/9b49fdcc-5796-4bb4-858b-62bb9747cd83) | 970 | 207 | V42 `13021b86`，29 窗，摘录第 10、26 窗 | V2 `078e577c`，标注汇编，32 节、970 条引用 | 0.98432936 |

B 站和 28 日午晚两场均有正式 PT-010 V36 概览与详述。29 日午场 `94ab3369` 首次输出数字不符，修复仍未覆盖重点引用。两笔已结 0.06613064 元，保留原失败，没有有效概览，未再派发详述。按授权由 `c5abf395` 无外呼汇编《下播分章汇编》，报告明确标明综合阶段未完成。28 日午、晚及 29 日午的报告分别有 2、3、3 个分章使用摘录。报告复核数字的要求与时间轴分开，摘录数量不能相加。材料缺口、生成方式和任务状态分别保留。

27 日午场的概览原需预留 0.349118 元。相同输入下按最高可用输出 8638 tokens 重新计算预留 0.221614 元。21:17:53 任务 `2e708b19` 已用满输出额度并返回 `length`，供应商回报 0.05564312 元，概览未通过。未重发，未调用依赖该概览的详述。21:17:56 以无外呼任务 `d6986704` 发布 38 窗的已验内容和原文汇编，含 4 个摘录章节。真正触发的是已结账失败的本地补救，未发单预算不足分支仅通过回归，未在真实任务中使用。

### 五场最终验收

21:18:17，在实际运行的 Worker 用只读事务核对 5 场当前版本，退出码 0。审查记录 `verify-832deed5-697109fc-747c087f-43c0548f-9b49fdcc-1798550291734632000.jsonl`。校对 3875 条，分段 776 窗，时间轴 114 窗（含 7 窗标注摘录），整场报告 124 节、3875 条引用。正文可读，全部引用和校对稿对应，五场原始转写摘要和 5016 条原始记录计数不变。旧版保留，原有四场覆盖缺口保留。3 份综合报告、2 份明确标注的章节汇编。不能据此声称五场的模型概览和详述全部成功。

| 本轮项目费用（元） | 供应商回报 | 无回执按上限核账 | 跨计价时段估算 | 预算占用 |
|---|---:|---:|---:|---:|
| 已结束的评测 | 1.28284888 | 0.31316800 | 0 | 1.59601688 |
| 历史五场重算 | 4.51659376 | 0.31381800 | 0.00361200 | 4.83402376 |
| 合计 | 5.79944264 | 0.62698600 | 0.00361200 | 6.43004064 |

重算账本 4819 笔供应商回报、8 笔经用户批准按上限核账、1 笔估算。合计 4828 笔，未决预留 0。最后一次授权后实际新增占用 0.19479800 元。重算预算余 0.16597624 元，不再追加请求。上限核账和估算均不证明供应商实际扣款。本表不含其他批次、其他对话或 Codex 用量。

21:18:45 复查四类录制保护对象均为空。9 个服务健康。API、Web 和 Scheduler 经并行设置项目更新，录制器仍为 `a28314ac2600`，重启 0。核对范围为本机服务及业务数据，未新增登录页面或听音测试。用户已将新直播验收移出本轮，未另派评测或新直播任务。本批到此停止。

## 早期快照与历史基线

上轮隔离实测的时间轴 9 窗中有 7 组双侧有效，79.7 → 87.3，26 次含 27 日概览合计 0.35940608 元。另一轮整场 PT-010 1.3.6 与 1.3.8 的 29 日完整新稿失败，补救稿 28 分，28 日 B 站短场 89 → 93。32 笔结算 1.25299136 元，另有一次超时未获回执，保留 0.297838 元未知预留，不能按已结或零元记账。都不作本轮正式发布证据。新授权评测分配为 PT-003/025/026 合计最多 1.50 元，PT-010 最多 3.50 元。重算另限 5 元，不重复识别。

14:51 只读查询五场可见历史任务，汇总四个模板经任务尝试关联的用量账本，排除评测。当前版本未发现人工来源的原稿、采用稿、时间轴或整场报告。已核实四个阶段授权，执行时仍须复查。

| 平台和场次 | 原报告版 | 正文条数 | 原四阶段费用（元） |
|---|---:|---:|---:|
| 抖音 27 日午 | 1 | 1448 | 1.84046972 |
| 抖音 28 日午 | 1 | 665 | 0.94998216 |
| 抖音 28 日晚 | 2 | 626 | 1.03922628 |
| B 站 28 日 22:13 | 1 | 166 | 0.27221024 |
| 抖音 29 日午 | 1 | 970 | 1.51106672 |

历史合计 5.61295512 元。校对 2.23796880 元，分段 0.79385812 元，时间轴 1.42619192 元，整场 1.15493628 元。实际预留与缓存可能变化，旧账不能保证本轮五场全部完成。已退役的 26 日奇点财情不处理。

## 只读重建与候选

14:52 在用 Worker 的 ready_coverage 对前四场与冻结版本完全一致，29 日报无语音证据越界。定位 7561158～7561160 毫秒视频缺口跨解码批次，两片 PCM 在 7561159 毫秒相接，前末包与后首包时钟均为 42538913/5625。历史逻辑只看后片的末包。按 ADR-224 核实直接接头的独立候选 3ae6168e 先复现失败，再通过音频边界、覆盖、时钟尾差、评测、关场与取窗等 77 项，Ruff、mypy 通过。14:55 独立低优先级进程以只读事务复核五场，29 日 970 条正文与原版相同，仅缺口变化。保留两段共 401 毫秒及录像恢复后新增的末尾 10258 毫秒音频缺口，保留尾部未核实。共享查询影响取窗、校对排版、主题发布、关场覆盖和巡检。主线同因修复独立集成，不重复覆盖。未修改录像、原始缺口或旧稿。

## 发布和验收

截至 15:37，9 张正式评测单，10 次模型调用。2 组有同源双侧有效结果。完整依据见[校对、分段与时间轴](upstream-1229.md)和[整场](../M1-07-pt010-1310.md)。评分为人工非盲小样本复核。模型未返回的候选不打分。

| 模板 | 正式证据与内容判断 | 本机发布状态 |
|---|---|---|
| 校对 PT-025 | 27 日午 f2add756。旧版建议存疑扩写“恒科”，新版保留口语简称。单个负例 80 → 100。没有证明纠错召回提升 | 15:36:32 发布 V5 1.0.4，原 V2 保留 |
| 分段 PT-026 | 29 日 bfe1c049 发送前拒绝。共享 Flash 注册误取校对授权，改成分别注入阶段授权。修复后 27 日 8425516c 基线超时 | V4，V5 草稿 |
| 时间轴 PT-003 | 29 日 ba0cc516 两侧均 94，保留情绪双向偏离，候选避免把推测写成定论，漏掉销量 40 多本。27 日 b023f419 基线 JSON 无效，银行资金和模拟发言归属未完成跨场核实 | V8，V10 草稿 |
| 整场 PT-010 | B 站短概览 b10511e3 数字，28 晚详述 28d02fcb 超长、分章 c8f9a9de 漏引，B 站详述 502e4603 超时。均止于基线，V33 未调用。29 日当前缺口与历史输入哈希不同，不替换送测 | V31，V33 草稿 |

PT-025 在本机 API 容器调用正式管理业务服务。复核录制保护、历史任务所属账号和阶段、批准场次、源正文摘要、旧版 ID、草稿 ETag、冻结三层版本、同源同模型、双侧校验及费用。以 f2add756-ad84-5d7b-9fea-6072837388f7 通过 check_release_evidence，短事务内加锁发布并写幂等回执及 prompt.published 审计。回查管理库当前版本 38f8704b-665e-4ed7-993e-2c1f94338af3。未验证新直播实际加载。

## 本轮费用

逐个 TaskAttempt、AgentRun、预留与账本复核。8 笔 reported 共 0.15901632 元。两笔超时分别经用户明确批准，按 [ADR-241](../../adr/ADR-241.md) 指定唯一任务及依据，用 reconcile_live_unknown 的 --apply 保守入账，复核审计 live.unknown_reconciled。均未给重发许可，重排 0，旧任务和原始失败保留。首次本对话默认预览被自动审批拒绝，先通过只读 SQL 确认范围，写账按两次明确授权执行。

| 单号 | 预留 ID | 账本 ID | 上限入账（元） |
|---|---|---|---:|
| 8425516c | 6c1cf4a1-919f-476e-8316-e720abeee9ec | 82b37018-d41e-408b-9db0-eec240065d08 | 0.08264000 |
| 502e4603 | 13239e9e-2a24-4685-addc-22c7b8068810 | 4f8b987b-09c7-4915-bdf9-768e8583a164 | 0.23052800 |

10 笔均 settled。两笔没有逐笔供应商回执，0.31316800 元为人工上限。评测计入 0.47218432 / 5 元，其中上游 0.12572064、整场 0.34646368。剩余 4.52781568 元。重算 0 / 5 元。上轮独立超时未计入本轮。

## 服务、代码和回退

- 主线 64ddc50f 集成两组候选，评测按单冻结双侧输出上限，清除已撤销手动重做的四条失效契约示例。15:08 API 完成，随后 audio-join-api-1b068b05 保留本轮源码。15:12 至 15:13 逐台更新批处理 1、2 和主 Worker。15:14 Web 0691ef5d 上线，页面与 49 个资源核对。分段修复 921e0660 经 15:19 至 15:22 三次逐实例交接完成。回执分别在本机 data/releases 下 live-quality-64ddc50f、quality-web-0691ef5d、live-quality-921e0660 的各服务 verified.json。
- 主线 check_live_recovery.py --service 按目标复查，切换窗口保护四类全空。持发布锁、只读基线核对、断网导入、独立 --no-deps，Worker 使用 worker_rollout.py --execute --expect-plan，逐台核实费用、积压、恢复接单和回退包。本轮没有切换 Scheduler 或 collector，录制器 a28314ac2600 的实例、启动时间、挂载不变，0 重启。无迁移。回退需从原已验版本创建回退版本，待冻结任务处理完再逐实例执行同一门禁。
- 并行 ASR 发布 pcm-guard-71d1fd79 后来仅切换批处理 1，保留本轮代码。[该次交接](../M1-unattended-20261229.md)基线内外各有一笔上述评测失败。15:35:32 只读 worker_backlog.py verify --baseline 原 pending 返回 3，blocked、failed、reconciliation_required，未结束、未知预留均 0。保留失败和交接证据，未绕过门禁。最终观察 9 个容器健康。连续两笔 180 秒超时后停止新增付费。无凭据 HEAD 返回 401，仅证明 HTTP 可达，尚无推理恢复证据。不能据此判定超时根因。

## 回归和剩余项

- 在 backend 设置 PYTHONPATH=src:tests，执行 python -B -m pytest -q tests/test_{audio_boundaries,coverage,audio_clock_tail,summary_stage_recovery,prompt_review_source,review_window_snapshot,pt010_context,pt010_finance_focus,analysis_review,live_evidence,live_window_summary,reading_layout,summary_attribution,summary_review_input,upstream_evidence,timeline_heading,closeout_audit,live_window_policy,prompt_review_delivery,review_model,provider_review_cap,openapi_contract}.py，325 项通过。scripts/validate_ai_contracts.py、scripts/validate_runtime_contracts.py、scripts/adr_relations.py --check 通过。修复后单跑 test_prompt_review_source 与 test_provider_review_cap 共 63 项通过。
- test_transcript_summary_plan 14 项通过。Web 在 apps/web 执行 pnpm exec vitest run src/pages/live/LiveSummary.test.tsx src/pages/live/digestText.test.ts --maxWorkers=1 共 163 项通过，pnpm api:check、pnpm run build 通过，有大分包提示。未做登录后浏览器和听音验收。
- 五场重算保留在独立分支 codex/quality-batch-1229 的 b53c695c，未合入或部署。整合阶段候选，防止普通扫描和派单抢占，按当前场次、阶段、模板、报告基线和累计费用复核。python -B -m pytest -q tests/test_quality*.py tests/test_*maintenance*.py tests/test_summary_stage_recovery.py tests/test_provider_review_cap.py 共 77 项通过，整合处五文件 Ruff、mypy 通过。宿主缺少 postgres 服务端，改用临时 PostgreSQL 17 合成数据，验证在途阻断、恰好 5 元可用、超额阻断及有最终版本才恢复普通派单。未验生产并发及真实重算。
- 待确认 Worker 交接及真实 Flash 链路恢复后，优先补 29 日分段、关键数字与模拟发言、28 日午场详述的独立同源对照。原超时单不重发。通过评审后分别发布。四项新版本齐备再逐场从校对开始，不重跑 ASR，重算任务数 0，历史稿保留。发布后自然开播的场次按真实加载、引用、数字、条件及可读终稿验收，可与历史重算并行。15:36:32 后暂无自然样本。
