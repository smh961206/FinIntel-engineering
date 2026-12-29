# M1-13 · R4 短片、缺音断点与下播尾批离线核验

2026-12-27，基线 `517d6130`，分支 `codex/m113-audio-tail-febc`。范围为 [D09-03、D09-04](../../product/confirmed/content.md#第-09-轮-实时处理与总结提速) 和 [UI-044](../../design/ui-ux.md#11-ui-验收清单) 的音频输入环节。沿用 [ADR-313](../../adr/ADR-313.md)、[ADR-188](../../adr/ADR-188.md) 与 [ADR-306](../../adr/ADR-306.md) 的验证边界。

**首批按片数触发，当前代码没有给出从有效语音到首稿的固定最长等待。** 下播后的最终清单可以释放不足五片的尾批，不用等下一片。最终清单何时可用、任务何时被执行、首稿何时可读，仍是三个独立问题。

## 模拟媒体时间

[滚动清单](../../../backend/src/finintel/recording/rolling.py#L243)逐片核对 CSV 和后继文件。前四片可进入播放尾部，音频批次只取完整五片。第五行 CSV 已出现时，仍须有第六个文件证明前一片关闭，无需等第六片录完。[连续录制](../../../backend/src/finintel/recording/continuous_processor.py#L55)给分段器的 TS 目标为 6 秒。以下均假设首片从 0 起算，后继文件在片界立即出现，核验与发布不占模拟时间。

| 合成输入 | 首批清单末端 | 第一片结束后还需等待 | 有效片长之和 | 解码组数 |
|---|---:|---:|---:|---:|
| 5 × 6 秒 | 30 秒 | 24 秒 | 30 秒 | 1 |
| 5 × 8 秒 | 40 秒 | 32 秒 | 40 秒 | 1 |
| 5 × 6 秒，第二片后空 1.444 秒 | 31.444 秒 | 25.444 秒 | 30 秒 | 2 |

固定 6 秒且无缺口时，已关闭 1、2、3、4 片后，在上述假设下还差 24、18、12、6 秒。有效语音从窗口起点开始，单是凑齐五片就用完首稿目标 15～30 秒的上沿。片长、断点以及后继文件出现时间都可变，30 秒不能充当墙钟上限。缺口处拆组发生在拿到清单后，不能提前释放窗口中断点前的两片。

[合成收尾](../../../backend/tests/test_r4_audio_tail.py#L74)逐一覆盖 1～10 片。1～4 片整场和 6～9 片末批在最终清单可用时获准解码，5、10 片整批没有额外空批。未声明尾批时，1～4 片在启动解码器前被拒绝。最后一片模拟 20,001 个 16 kHz 样本，时长 1,250.0625 毫秒，登记终点向上取整为 1,251 毫秒。核对了原 PCM 字节与 WAV 输入契约。测试走[同步封存](../../../backend/src/finintel/recording/supervisor.py#L637)和临时清单，另用模拟 STOPPED 运行测试派发。正式自动录制启用[异步封存](../../../backend/src/finintel/entrypoints/auth_collector.py#L184)，[最终批次数](../../../backend/src/finintel/recording/deferred_archive.py#L265)同样向上取整，未运行真实关场或事务。

## 短片与缺音

[派发用例](../../../backend/tests/test_r4_audio_tail.py#L177)用模拟包时钟、解码结果和停顿候选驱动 [dispatch_audio](../../../backend/src/finintel/recording/dispatch.py#L423)。表中次数是首次调用模拟 `enqueue_asr` 的次数。数据库、存储、任务创建和供应商均使用替身，没有生成实际请求或费用。

| 合成输入 | 解码次数 | 送入识别的范围，毫秒 | 首轮建任务次数 | 完整登记后重扫新增 |
|---|---:|---|---:|---:|
| 5,999 毫秒，候选切点 3,000 | 1 | [0, 5999) | 1 | 0 |
| 6,000 毫秒，同一候选切点 | 1 | [0, 3000)、[3000, 6000) | 2 | 0 |
| 6,000 毫秒，无候选 | 1 | [0, 6000) | 1 | 0 |
| 两个 TS 之间缺音 1,444 毫秒 | 2 | [0, 640)、[2084, 2724) | 2 | 0 |
| 一片内 AAC 包时钟前跳 1,444 毫秒 | 1 | [0, 640)、[2084, 2724) | 2 | 0 |

[停顿切分](../../../backend/src/finintel/recording/speech.py#L78)保留 120 毫秒前导，切点任一侧短于 3 秒时放弃这次可选切分。30 秒连续批次给出 9 个有效候选，当前最多产生 7 段。该限制只适用于单个连续组。片间缺音按清单拆组，片内跳变按合成包证据切开原 PCM，两个 640 毫秒短片均保留。按序拼回各段载荷与原样本逐字节相同，时间坐标保留断点。重复扫描使用已登记分片及任务的模拟查询结果，不能证明真实数据库并发、供应商幂等或计费。

## 等待边界

| 环节 | 代码约束或模拟结果 | 解释 |
|---|---|---|
| [录制检查](../../../backend/src/finintel/recording/continuous_processor.py#L209) | 循环休眠 0.25 秒，检查完成后正常 1 秒再检查，核验异常 5 秒。异步交接排空预算 0.75 秒 | 源码核对。仍要等在途核验退出，排空预算不能当作封存完成时间 |
| [异步封存](../../../backend/src/finintel/recording/deferred_archive.py#L345) | 每页最多 8 个运行，工作结束后休眠 5 秒。模拟工作 0、7 秒时，两轮起点分别相隔 5、12 秒 | 同一页串行处理。失败后单次退避为 15、30、60、120、240、300、300 秒，提前 1 毫秒不重试，到点允许尝试。300 秒仅限制单次退避 |
| [音频维护](../../../backend/src/finintel/live_maintenance.py#L46) | 每轮工作后休眠 1 秒。模拟工作 0、7 秒时，两轮起点相隔 1、8 秒 | 仅模拟轮询。历史空闲扫描还有 5 秒节流，分页、前序运行封存和已有积压会继续影响可用时间 |
| [包核验](../../../backend/src/finintel/recording/dispatch.py#L266)、[解码](../../../backend/src/finintel/recording/audio.py#L68)、[停顿检测](../../../backend/src/finintel/recording/speech.py#L62) | 逐次包探测超时 10 秒、解码通信超时 30 秒、停顿检测超时 8 秒 | 源码核对。可能有额外探测、多组处理或失败重试。60 秒的解码样本上限只限制媒体长度 |

若两次扫描均在首个相关页面命中、无积压、无异常、忽略工作本身及调度开销，封存与派发的两个休眠窗口合计最多约 6 秒。条件变化时没有可承诺的端到端上界。此估算不包含等待最终清单所需的核验、解码、识别排队和外部响应，也不把下播确认周期机械加到每一批。

## 复现与交接

仅借用主仓已安装的解释器与 Ruff，从本工作树 `backend/src` 导入代码。未启动 FFmpeg、FFprobe、PG、浏览器或运行服务。未访问真实媒体、平台或密钥，不涉及空转写核验。

```sh
VENV="$HOME/FinIntel-engineering/backend/.venv"
cd backend
export PYTHONPATH=src:tests
"$VENV/bin/python" -B -m pytest -p no:cacheprovider --tb=short -q tests/test_r4_audio_tail.py
"$VENV/bin/python" -B -m pytest -p no:cacheprovider --tb=short -q \
  tests/test_r4_audio_tail.py \
  tests/test_deepseek_asr.py::test_spool_groups_stable_across_gaps_and_checkpoints \
  tests/test_deepseek_asr.py::test_real_audio_start_preserves_packet_time_and_gap \
  tests/test_deepseek_asr.py::test_repeated_aac_gaps_keep_all_samples_and_original_positions \
  tests/test_idle_maintenance.py::test_old_sessions_sleep_until_due_but_live_is_immediate \
  tests/test_idle_maintenance.py::test_audio_page_reuses_only_matching_confirmed_manifests
"$VENV/bin/ruff" check --no-cache tests/test_r4_audio_tail.py
"$VENV/bin/ruff" format --check --no-cache tests/test_r4_audio_tail.py
MYPYPATH=src:tests "$VENV/bin/python" -B -m mypy --strict tests/test_r4_audio_tail.py
git diff --check 517d6130..HEAD
```

- 提交依次为 `afb59e96`、`000cd2ea`、`4031d656`。专项 24 项通过，pytest 实际用时 2.32 秒。包含专项的相邻回归 30 项通过，pytest 实际用时 16.73 秒。两次测试、Ruff、严格 mypy 与差异检查均退出 0。运行耗时只代表本机测试过程。
- 仅新增测试和本报告，无生产代码、参数、迁移或服务发布目标。回退可按提交撤回测试及报告。串行集成时可在 `docs/development/progress.yaml` 的 `tasks.M1-13.evidence` 追加 `docs/development/M1-13/audio-tail-offline.md`，本次未改共享文档。
- 建议待验段落为「D09-03、04 已有短片和下播尾批离线基线。待评测快首段、最大等待、跨批上下文及下游实际请求数。按有效语音起点实测首稿 15～30 秒、持续原稿 15～45 秒、校对 30～60 秒、正式段落 45～90 秒。保留正式依赖和 UI-044 验收。」本轮未验收这些目标。
