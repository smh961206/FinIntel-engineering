# M1-03 · 真实录制音频、ASR 适配与实时逐字稿

> 首次离线联调记录。后续 [ADR-200](../../adr/ADR-200.md) 将按停顿切分扩展到新真实批次。五片窗口用于解码，每段封存音频独立转写。[ADR-304](../../adr/ADR-304.md) 所述短碎片合并仍为规划。

2026-12-20。范围为 M1-03 的前三项开发，依据 [ADR-151](../../adr/ADR-151.md)、[ADR-048](../../adr/ADR-048.md)、[FR-04 / AT-004](../../product/PRD.md) 和[录制契约](../../architecture/capture-media.md)。M1-02 正式依赖门槛保留，本轮为离线联调。

## 实现

| 环节 | 实现 |
| --- | --- |
| 实际录制媒体 | `recording/dispatch.py`、`recording/recovery.py` 按已授权场次消费真实连续录制清单，验证租约/已关闭状态、摘要、音轨逐包时间、PCM 样本与范围，固定五片批次、实际尾片和缺口拆批。先封存 WAV 再持久投递，缺任务可补投。 |
| 供应商 | `ai/deepseek_asr.py` 复用 POC-04 的 HTTPS multipart ASR 合约；只从已核验音频目录读取，经 ProviderRegistry 限制并发。金额按明确价格和供应商返回用量计算，已支付/可能支付的异常保留对账。 |
| 正式入口 | `entrypoints/worker.py` 增加显式 `live_asr` 模式，独立、受控场次配额和真实 ProviderConfig。未指定、无预算或无凭据时不启用。原默认 Fake 保留。 |
| 实时原稿 | `transcription/persistence.py` 复用 Task、Outbox、hold、ledger、不可变原稿、SourceAnchor 与 SSE 事务发布。实际 Provider 标记和请求号持久化，现有 Web 事件和逐字稿读取路径继续刷新。 |

录制采集器不向 ASR 供应商直接发送媒体，不新增任何平台请求。真实录制前序仍未封存或媒体包边界无法核验时保留待处理输入，失败的候选批次不会被当作连续 PCM 声称通过。

## 经审核后的试用配置

只在 Worker 的独立配置中设置。默认 Compose 配置和运行实例不改动。以下列出原首次试用配置名与用途。ADR-160 后，凭据文件和价格参数仅用于首次迁移，已导入的 ASR/Flash 密钥、模型、接口、价格及预处理由外部服务管理中心的已发布版本提供；场次授权及部署预算继续有效。

| 配置 | 说明 |
| --- | --- |
| `FININTEL_MODE=live_asr` | Worker 受控 ASR 模式 |
| `FININTEL_PAID_CALLS_ENABLED=true` | 明确打开付费调用 |
| `FININTEL_ASR_SESSIONS` | 已获授权的场次 UUID，逗号分隔 |
| `FININTEL_ASR_API_KEY_FILE` | Worker 专用私有 DeepSeek 接口密钥文件路径 |
| `FININTEL_ASR_RATE_PER_HOUR` | 用户审核的人民币每小时价格 |
| `FININTEL_ASR_PRICE_VERSION` | 已核验价格快照编号 |
| `FININTEL_DAILY_LIMIT`、`FININTEL_MONTHLY_LIMIT` | 正数预算上限，人民币 |

实际启用前需确认价格、场次、预算、供应商密钥挂载及 ADR 审核，构建含运行依赖的新 Worker 镜像。当前仅验证程序，不产生任何实扣。

## 验收口径

- CAP-05、DB-05、FLOW-04、UI-008、AT-004 的离线真实接口合约与持久链路有证据，真实平台长时及真实 ASR 仍待验收。
- AI-02 正式校对及独立真值质量评测待后续实施。
- 本轮不运行平台录制、不调用付费 API、不部署，也不修改正式数据库。临时数据库仅用合成媒体及 HTTP Mock。无数据库迁移。

## 实际验证

| 命令 | 结果 |
| --- | --- |
| `pytest -q tests/test_deepseek_asr.py tests/test_config.py tests/test_ai_providers.py tests/test_transcription.py tests/test_transcription_recording.py tests/test_secrets.py tests/test_runtime_contracts.py tests/test_timeline_delta.py` | 最终 79 项通过，退出 0。包含请求字段、损坏媒体拒绝、429、HTTP 异常、精确供应商路由、显式场次和预算门禁。 |
| `bash scripts/test_m1_pipeline.sh` | 完整临时 PostgreSQL 17.12 / FFmpeg 回归 186 项通过，退出 0。模拟常态录制滚动清单，录制尚在运行时首批识别即持久发布，随后封存尾片补齐；已发表原稿、锚点、费用及事件一致。此后精确供应商路由增量以 `PYTEST_ADDOPTS="-k 'test_real_asr_pipeline or test_live_pipeline or test_asr_'" bash scripts/test_m1_pipeline.sh` 复跑 30 项通过、156 未选择，退出 0。 |
| `pnpm exec vitest run src/sse/events.test.ts src/pages/LivePage.test.tsx --maxWorkers=1` | 2 文件、51 项通过，退出 0。保留 jsdom 媒体能力提示。 |
| `uv lock --check --offline` | 退出 0，101 个包；本机严格沙箱首次出现系统配置错误，受控环境离线复查通过。 |
| 变更范围 Ruff 检查、格式与 mypy | 退出 0，18 个 Python 文件通过；最终配置测试增量另行检查通过。 |
| `scripts/validate_final_design.py` | 工作区存在实际部署使用的本地配置和密钥目录，脚本在纯文档环境断言处退出 1。仅将 Git 文件及本次修改装入隔离快照后，56 个任务、195 个验收/POC ID、151 份 ADR 的检查退出 0。 |

实际 PG17 测试开始前均按保护门禁只读核验。一次最终定向复跑发现李大霄抖音监控为 UNKNOWN，测试立即退出，状态自然恢复后门禁为空再行验证。未使用申明辉豁免、未停止任何真实录制。所有真实 ASR 响应测试均使用本机模拟 HTTP 服务器；现有 POC-04 真实调用证据独立保存。

## 真实付费试验补充

用户随后批准十次真实调用、总费用不超过 2 元。已完成本人 B 站与抖音的已封存真实录制各五段，十次真实 ASR 请求及完整原稿事务成功，刊例价账本合计 0.06651668 元。修复真实音轨包 PTS 与视频片界的映射问题。未部署、未启用长期自动付费，详见[真实付费验收](paid-asr-20261220.md)。
