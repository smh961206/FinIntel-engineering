# M1-03 空识别证据与检查点回放候选验证

2026-12-27，专项候选合并提交 `243a6d2b`，包含 `517d6130..7010351d` 的五笔提交。AT-004 和 CAP-05 仅补充离线证据，正式验收仍依赖 M1-02。

## 核验结果

- 按 [ADR-276](../../adr/ADR-276.md) 和 [ADR-306](../../adr/ADR-306.md)，[覆盖统计](../../../backend/src/finintel/timeline/coverage.py)兼容历史单次已结算空响应。声明两次调用时须核实两份明细的角色、处理方式、请求号、时长、用量、结果和费用。证据缺失或冲突时不能认定该区间已核验为空。空识别不计入正文覆盖率，也不能证明音轨静音。
- [检查点回放](../../../backend/src/finintel/transcription/persistence.py)按保存的两次调用恢复 `still_empty` 或 `recovered`。单次响应不推断曾增益。合成案例中，已结算且缺少唯一可信检查点时停止自动重试，未再次调用识别、预留或结算。
- [合成测试](../../../backend/tests/test_live_empty_asr_diagnostics.py)保留了增益为零时处理前后 PCM 相同的样本。现行 [ADR-246](../../adr/ADR-246.md) 在该条件下仍可能发起第二次识别。本批未调整恢复准入、预算或费用策略。

## 验证范围

在 `backend` 目录使用本工作树源码与现有 Python 3.12 环境，以下命令均退出 0。前两项分别通过 26、10 个用例，无跳过。

```sh
python -m pytest -q -p no:cacheprovider tests/test_live_empty_asr_diagnostics.py --tb=short
python -m pytest -q -p no:cacheprovider tests/test_asr_empty_recovery.py tests/test_coverage.py --tb=short
ruff check src/finintel/timeline/coverage.py src/finintel/transcription/persistence.py tests/test_live_empty_asr_diagnostics.py
ruff format --check src/finintel/timeline/coverage.py src/finintel/transcription/persistence.py tests/test_live_empty_asr_diagnostics.py
mypy --follow-imports=silent src/finintel/timeline/coverage.py src/finintel/transcription/persistence.py tests/test_live_empty_asr_diagnostics.py
```

使用内存音频、模拟数据库和供应商。未执行隔离 PG、真实转写、费用核账或部署。待验证真实落库及恢复后的版本保护和账本一致性。无迁移，回退时撤销本批对覆盖统计及检查点回放的修改，保留原始记录与费用证据。
