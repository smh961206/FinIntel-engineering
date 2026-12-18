# M1-04 · 下播后的录制与文本覆盖率

2026-12-17。依据 [BR-05、AT-005](../../product/PRD.md)、[采集媒体契约](../../architecture/capture-media.md)、[下播工作流](../../ai/ai-workflows.md)、[ADR-054 提案](../../adr/ADR-054.md)。仅验证单场、单分 P 的本地离线样本，保留正式报告和索引验收。

## 统计口径

[覆盖快照](../../../backend/src/finintel/timeline/coverage.py)要求场次处于 FINALIZING 或 CLOSED，平台已确认 OFFLINE，存在结束时刻且录制运行均已终止。用于等待尾片的时刻取下播时间与各运行结束时间中的最晚值。会话偏移从首次捕获起算，不能推断首次捕获前的平台内容。分母取已登记媒体、封存终点和已知缺口的最远边界，不使用墙钟差或分片数量推算。末段未核验、缺口开放或没有正长度范围时，总时长和比例留空。开放缺口之后又出现媒体时拒绝矛盾输入。

- 音频、转录和校对时长各自按毫秒半开区间取并集，重复覆盖只计一次。比例字段 audio_bps、transcribed_bps、corrected_bps 统一除以已知范围，乘一万后向下取整。音频为登记过的音轨，不能证明原始文件仍可播放。
- 保留录制缺口的原因和精度，计算时合并扣除。逐级做区间差，分别列出缺少音频、缺少 ASR 原稿及缺少校对的范围。未核验尾端标为开放缺口。任何缺口或无稿均标记 partial。
- 原稿、锚点、引用文本、音频轨与定位范围须一致。校对版本须关联相同原文及锚点。行按实际起点、终点、锚点排序，保留原文与当前文本。发布时锁定场次、内容、录制与分片、原稿及校对输入，复读快照。迟到变更须重新生成报告，不改旧证据。

## 验证

在 backend 下运行，静态检查范围为 src/finintel/timeline/coverage.py、tests/test_coverage.py 和 tests/integration/test_coverage_db.py。

- `.venv/bin/ruff check`、`.venv/bin/ruff format --check` 和 `.venv/bin/mypy` 对上述三文件均退出 0。
- `.venv/bin/pytest -q tests/test_coverage.py --tb=short` 退出 0，4 项通过，覆盖重叠、乱序、未知终点、整除取整、完整覆盖和矛盾输入。
- [临时 PG17 样本](../../../backend/tests/integration/test_coverage_db.py)验证部分转录、迟到人工校对、原文保留、封存时刻和平台状态拒绝，统一命令和结果见[并行记录](../M1-parallel.md)。

未验证长场次性能、多分 P、真实模型和完整下播 DAG。未新增迁移或公开接口。回退时先暂停报告派发，核查覆盖快照已冻结的在途任务，再随报告处理器回退读取逻辑，保留已发布版本及引用。
