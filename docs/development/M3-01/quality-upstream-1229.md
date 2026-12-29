# M1-03、M1-04、M3-01 五场定向重算上游支持

依据 [ADR-331](../../adr/ADR-331.md)。仅提供内部单步计划和处理器，未启动重算、未切换服务、无数据库迁移。不得以此记录代替五场实测。

## 编排约定

- 依赖 `finintel.quality_batch` 的五场白名单、批次身份、费用准入。由调度方核对已正式发布的新版本、全账号录制保护、日常历史扫描隔离和预算。必须使用 Worker 实际加载托管价格后的两个 pilot，不能用未加载价格的环境值代替。
- `await finintel.quality_upstream.plan_upstream(db, session_id=..., batch_id=BATCH_ID, code=..., correction=..., reading=..., analysis=..., seed=...)`。analysis 为同一运行栈的 AnalysisHandler，seed 由 load_seed 读取当前校对词库。按 PT-025、PT-026、PT-003 串行。函数只读取数据，返回一个 TaskDraft 后由编排方在准入检查下提交。前单终态、已结算与产物均核对后再取下一单。失败、基线冲突或不明确时停止。None 只意味着无待建项，须另核对各阶段实际交付，尤其是本地确定的排版边界。
- 校对沿用原始 ASR、相邻版本、校时核验、词典和批准词对，保留原稿及历史引用。分段冻结最新窗口、音频缺口和已发布三层模板，不用历史任务幂等键。本批禁止人工重做入口、模拟输出、失败补偿替代。
- 时间轴按现有 3～5 分钟选择规则分窗，末尾允许短窗。仅支持五场已有机器时间轴。每窗走 PT-003 真实调用，保存单窗结果与 run_id，不逐窗覆盖旧版。最后一窗复核全部引用、输入摘要和版本后才在发布事务内切换，保留回溯映射。缺口按现行证据规则保留。普通直播和 PT-010 沿用各自路径。
- 回退前停止派发并核对在途任务、费用和已发布版本，保留现有记录和检查点。旧 Worker 不兼容限定批次身份，须先排空。

## 离线证据

在 3ec1a03f 公共限额模块上执行，未连接正式队列。以下命令在 backend 下运行，Python 使用工程锁定环境，PYTHONPATH 为 src:tests。pytest 共 269 项通过，Ruff 和 mypy 覆盖本次五个源码文件和专项测试。专项测试使用合成输入及 Mock，验证双重身份、阶段与模板基线、人工修改、空基线、漏引乱序拒绝、失败检查点和最后窗口统一发布。未验收正式发布、数据库并发和供应商调用，未接入日常自动派发。

```sh
python -m pytest -q tests/test_quality_upstream.py tests/test_quality_batch.py tests/test_real_correction.py tests/test_live_window*.py tests/test_reading_layout.py tests/test_correction_inputs.py tests/test_timeline*.py tests/test_final_timeline*.py tests/test_live_reading_schedule.py tests/test_analysis*.py tests/test_prompt_review*.py --tb=short
python -m ruff check src/finintel/quality_upstream.py src/finintel/timeline/quality_windows.py src/finintel/transcription/real_correction.py src/finintel/transcription/reading_layout_jobs.py src/finintel/timeline/analysis.py tests/test_quality_upstream.py
MYPYPATH=tests python -m mypy src/finintel/quality_upstream.py src/finintel/timeline/quality_windows.py src/finintel/transcription/real_correction.py src/finintel/transcription/reading_layout_jobs.py src/finintel/timeline/analysis.py tests/test_quality_upstream.py
```
