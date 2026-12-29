# M1-03 同一音频的分批、邻文与请求核对

## 问题与范围

2026-12-30。按 [D09-03、04](../../product/confirmed/content.md#第-09-轮-实时处理与总结提速) 和 [ADR-304](../../adr/ADR-304.md) 核对快首批是否挤压下游，续接 [24、25 秒等待对照](../M1-transition-20261229.md#续批等待对照)。同一份输入分别走现行固定五片与已存在的离线候选，检查停顿切点、低幅信号、缺口两侧、尾段、跨批邻文，区分识别、校对、阅读窗口与模型请求。只做隔离验证。没有用户实录、平台、供应商调用、真实账单或默认参数变动。

## 开源调查

12 月 30 日在 GitHub 检索 `vad collect_chunks speech timestamps`、`vad path:tests`、`condition_on_previous_text` 和 `timestamps path:tests`。选择有明确声音边界或跨窗策略且有转写断言的两个上游，均未归档。以下用相同的连续音频、低幅区间和报告缺口比较，未下载权重或运行上游模型。

| 方案 | 实现和验证 | 对本任务的启发与限制 |
| --- | --- | --- |
| faster-whisper [录音区间与分组](https://github.com/SYSTRAN/faster-whisper/blob/619594221564e7928c830db85773aa407a047dcc/faster_whisper/vad.py#L199-L290)、[回填位置](https://github.com/SYSTRAN/faster-whisper/blob/619594221564e7928c830db85773aa407a047dcc/faster_whisper/transcribe.py#L571-L581)、[测试](https://github.com/SYSTRAN/faster-whisper/blob/619594221564e7928c830db85773aa407a047dcc/tests/test_transcribe.py#L64-L142)、[MIT](https://github.com/SYSTRAN/faster-whisper/blob/619594221564e7928c830db85773aa407a047dcc/LICENSE) | [1.2.1](https://github.com/SYSTRAN/faster-whisper/releases/tag/v1.2.1) 的发布记录涉及显式片段和 VAD。12 月 21 日的[解码改动](https://github.com/SYSTRAN/faster-whisper/commit/619594221564e7928c830db85773aa407a047dcc)减少临时内存。按语音区间和最长时长分组，保存原区间以复原时间。 | 借鉴逐样本保全与来源检查。压缩停顿、拼接离散片段容易掩盖缺口，VAD 和 CTranslate2 增加模型与运行成本。保留原音频及已有切分。 |
| Whisper [窗口与上文](https://github.com/openai/whisper/blob/86098128c0b4f24f0e2aa2994de830614b474227/whisper/transcribe.py#L270-L297)、[重置](https://github.com/openai/whisper/blob/86098128c0b4f24f0e2aa2994de830614b474227/whisper/transcribe.py#L500-L506)、[测试](https://github.com/openai/whisper/blob/86098128c0b4f24f0e2aa2994de830614b474227/tests/test_transcribe.py#L11-L42)、[MIT](https://github.com/openai/whisper/blob/86098128c0b4f24f0e2aa2994de830614b474227/LICENSE) | 可按窗口承接或重置解码提示，测试文本组合与词位置。检索到的发布记录为 [v20250625](https://github.com/openai/whisper/releases/tag/v20250625)，[8 月 31 日提交](https://github.com/openai/whisper/commit/86098128c0b4f24f0e2aa2994de830614b474227)涉及英文数字处理，不能据此推断中文质量。 | 参考上文边界的断言。现有 ASR 按 WAV 请求，邻文由后续校对冻结。换成本地 PyTorch 推理会改变费用和资源边界。 |

本轮只借鉴测试思路，沿用现有分批重放、FFmpeg、PG17、提示词编译器、服务适配器和本地 HTTP 替身。无源码复制、依赖调整或新提示词，未改变 ASR、PT-025 和 PT-026 的业务规则。

## 同源实验

[隔离用例](../../../backend/tests/integration/audio_batches_pg.py)固定 16 kHz 单声道 PCM。先送九个 6 秒片，留 1.2 秒缺口，再送一个 6 秒片和 640 毫秒尾片。三个区段含静音，另三个含振幅 21 的弱信号。每种计划保留全部 970240 个样本，拼回原始字节完全相同，54.000～55.200 秒之间没有填入样本。用原有停顿检测和切点规则。测试从已解码波形开始，未把 TS 关键帧、解码器启动或关场核验时延计入首批。

- 每片放置一个合成输入标记。同一批文字按实际音频范围分配。HTTP 替身核验每次请求中的 WAV，按固定标记返回同一串文字。每次校对都走 PT-025，替身返回零处修改。分段只在 PT-026 发放的候选中选择句末与必选中断。每段原文均有两个句末，因而这些窗口实际调用了替身。真实内容的窗口可能只需系统边界。
- 一组收齐识别结果再校对，另一组逐批送入。逐批模式只传入当时已到的连续邻文。前批最后一句没有未来邻文，下一批首句能看见前批末句，缺口两侧互不可见。每一轮按真实窗口扫描，直播中第六句仍等后文，关场后补齐尾窗。复读发布版本，核对原坐标、正文、来源以及缺口前的强制段落结束。
- 复投同一音频得到同一个成功任务。校对和排版再次扫描后，任务数、外发次数和已结算账本逐项一致。执行使用临时库和任务处理器，未更换运行实例，也没有故意中断真实进程。

| 分组 | 首批封口时间 | ASR 请求 | PT-025 请求 | PT-026 请求 | 逐次向上取整合计 | 替身账本合计 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 固定五片 | 30 秒 | 7 | 7 | 2 | 63 秒 | 0.01415002 |
| 快首批，续批等 24 秒 | 12 秒 | 7 | 7 | 2 | 63 秒 | 0.01415003 |
| 快首批，续批等 25 秒 | 12 秒 | 6 | 6 | 1 | 62 秒 | 0.01281114 |

每行取一场，两种到件顺序的次数相同。替身价目为音频每小时 0.50，每百万输入和输出分别为 2、8，每次文本固定输入 100、输出 50。用 Python Decimal 对照逐条已结算记录，逐次取整会使相同总秒数出现末位差异。以上为测试数值，实际供应商调用与新增支出均为零。

**保留现行固定五片。** 25 秒方案在这个样本刚好从七片降到六片，少开了第二个阅读窗口。此前[无停顿样本](../M1-transition-20261229.md#续批等待对照)仍显示快首批可能增加请求。单场模拟无法外推识别质量、费用或时延达标率。下一项是离线核对版本化批次记录在补投、重启及旧清单上的兼容性。有效语音到四阶段可读的真实时间、真实语义、费用及用户评审继续保留。

## 复验

00:41、00:42 主线录制保护四类为空。隔离 PG 17.12 运行 `bash scripts/test_m1_pipeline.sh --audio-batches`。先核验整批三项，再加逐批对照，最终六项均通过、无跳过，退出 0。入口限制本机 Docker、临时卷、回环地址、1 CPU、512 MiB，逐一检查三组两种顺序。00:41 另跑 `bash scripts/test_m1_pipeline.sh --archive-audio`，自动补音、关场校核及心跳保护 12 项通过，退出 0。

```sh
PYTHONPATH=backend/src:backend/tests:scripts backend/.venv/bin/python -B -m pytest -q --tb=short -p no:cacheprovider \
  scripts/test_{worker_resume_entry,evaluate_audio_batches}.py backend/tests/test_r4_audio_tail.py
```

联合回归 115 项通过。入口参数、远程 Docker 拒绝、漏选、旧批次、尾批和断点均在范围内。变更 Python 文件 Ruff、格式和 mypy、Shell 语法、历史与当前台账检查均退出 0。仅测试入口、隔离用例和文档，撤回测试提交即可回退。无服务发布、运行迁移、现役录制或费用变化。开发侧 Token 用量不可见。
