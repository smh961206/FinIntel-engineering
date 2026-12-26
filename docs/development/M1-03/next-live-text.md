# M1-03、M1-04 下一场自动文字处理

> 历史试用记录。以下 `auto_apply` 仅说明当时配置。新校对按 [ADR-293](../../adr/ADR-293.md) 和 [ADR-304](../../adr/ADR-304.md) 统一经过大模型，长期处理的准入范围见 [ADR-179](../../adr/ADR-179.md)。

按 [ADR-169](../../adr/ADR-169.md) 实现，2026-12-21 仅完成离线验证。生产配置未修改。

## 配置范围

| Worker 配置 | 要求 |
|---|---|
| FININTEL_ASR_NEXT_LIVE | 已授权单场范围及 ASR 上限，不能与指定 ASR 场次列表并用 |
| FININTEL_CORRECTION_PILOT | 可选，session_id 为 next_live，另设 limit_cny 和 max_calls，auto_apply 默认关闭 |
| FININTEL_READING_LAYOUT_PILOT | 可选，session_id 为 next_live，另设 limit_cny 和 max_calls |

仅在授权的 live_asr 模式使用。价格和凭据取自服务管理中心。未提供文字处理配置时维持现状。自动采纳仍限明确批准的词库候选。用户本次未提供新的付费场次及金额，未创建任何真实配置。

## 实测

- 在 backend 运行 .venv/bin/ruff format --check、.venv/bin/ruff check 和 MYPYPATH=tests/integration .venv/bin/mypy，覆盖修改的 10 个 Python 文件，退出 0。
- 在 backend 运行以下定向测试，72 项通过，退出 0。覆盖无场次等待、失效绑定、预算等待、重启后旧清单、延迟封存及 ASR 未结束时阻止尾窗。
- 在仓库根运行下列临时 PG17.12 专项，6 项通过，退出 0。包含合成流下一场 ASR、归档授权隔离、校对预算、自动联调及分段版本失效。使用 HTTP Mock，未接真实供应商。

```bash
(cd backend && .venv/bin/python -m pytest -q tests/test_{config,live_reading_schedule,reading_layout,live_maintenance,real_correction,deepseek_asr,correction_inputs}.py --tb=short)
bash scripts/test_m1_pipeline.sh --next-live-text
```

自动联调用七个短合成音频分片直接提交 ASR，调用正常 Worker 执行器，手动驱动维护扫描回调。第一次完成一段校对后重建 Worker，余下六段恢复并发布一个在播窗口。下播且录制未结束时不发布尾窗，封存后再次重建 Worker，补齐尾窗并复扫。最终 ASR、校对、分段请求分别为 7、7、2 次。录制滚动清单派发由单独的合成流测试覆盖。未模拟进程硬崩溃、真实浏览器、真实模型质量或多人并发。

首次临时库运行两个完整测试文件，4 项通过、2 项失败，退出 1。test_authorized_prompt_review_pipeline 和 test_reading_prompt_review 在发布 PT-025、PT-026 候选时返回 HTTP 409，评测未满足发布基线一致性门槛。专项只检查直播流水线，不含这两项。发布校验保持原状，未将其记为通过。后续应核对模型快照中的输入长度与模型参数比较、策略及价格版本。

本轮实际部署目标三次只读检查均为空，未使用任何豁免。只运行独立临时库，无正式库写入、真实平台访问、付费或部署。下一步验证跨进程中断恢复、真实授权场次的在播页面和自然下播，长期多场仍需单独授权设计。
