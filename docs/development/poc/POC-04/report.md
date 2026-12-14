# POC-04 Stage A 证据报告

## 1. 基线与范围

- 任务：POC-04 DeepSeek ASR 与 Provider 能力。
- 验收追踪：CAP-05、AI-01、AI-02、AI-03、FLOW-04。
- 基线提交：`3e1d97864de52f32f2ad02e6e623f5712994809a`。
- 日期：2026-12-14。
- 状态：**MOCK_ONLY**。未调用真实 DeepSeek，未取得真实质量、账号、账单或供应商限流证据。

POC-04 的 `explicit_paid_budget` 门槛仍未满足。“开始 POC-04”只触发了离线实现，不构成
对具体 API Key、费用上限、数据出境范围或真实媒体样本的授权。

## 2. 环境

- 主机：macOS 26.7.3，Darwin 25.6.0，arm64。
- Python：3.12.12。
- uv：0.9.27。
- 锁定依赖：`poc/POC-04/uv.lock`。
- 执行方式：独立 `poc/POC-04/.venv`，未启动产品服务、Docker、平台采集或支付调用。

## 3. 实现

### 3.1 Provider 契约

- ASR：`POST /v1/tools/asr`，multipart `file`；验证 16 位 PCM WAV、单/双声道、
  8/16/22.05/24/32/44.1/48 kHz、120 秒和 8 MiB。
- OCR：`POST /v1/tools/ocr`，multipart `file` 与 `purpose`；严格校验 `page_count`、
  连续页码、`stop/length` 和 Token usage。
- Vision：`POST /chat/completions`，`deepseek-flash`，把 JPEG/PNG/GIF/WebP 按文件
  内容识别后作为 `image_url` 内容块发送。
- JSON Output：`response_format={"type":"json_object"}`；空内容、截断、非 JSON 和非对象
  根节点均失败关闭；有效 JSON 再经 JSON Schema 2020-12 主机校验。
- 错误：无自动重试和静默模型替代；映射 400/401/402/403/408/413/429/503/504；
  `Retry-After` 被保留。连接失败与请求可能已发出但响应未知分别标记 `not_sent` 和
  `sent_result_unknown`。

### 3.2 预算与隔离

- 调用前按保守价格估算预留，成功后以已知 usage 结算；未发送或供应商明确未计费时释放，
  请求已发送但金额未知时进入 unknown 并持有预算，禁止自动重发。
- 价格和并发限制来自带日期及官方来源的 JSON 快照，不在 adapter 中硬编码现价。
- 5 场模拟采用全局 ASR 并发 8、单场 2；录制侧生成与 AI 处理相互独立。
- 尾片、乱序、迟到、超时重试、预算等待和永久失败均产生显式状态；永久失败形成
  `MISSING` 和区间缺口，不伪装成功。

官方文档核对来源：

- [语音识别](https://api-docs.deepseek.com/zh-cn/guides/asr/)
- [OCR](https://api-docs.deepseek.com/zh-cn/guides/ocr/)
- [图像理解](https://api-docs.deepseek.com/zh-cn/guides/vision/)
- [JSON Output](https://api-docs.deepseek.com/zh-cn/guides/json_mode/)
- [模型与价格](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)
- [限速与隔离](https://api-docs.deepseek.com/zh-cn/quick_start/rate_limit/)

## 4. 实际命令与结果

| 命令 | 退出码 | 实际结果 |
|---|---:|---|
| `./scripts/poc04_code_checks.sh` | 0 | `uv lock --check`；Ruff 与 format 通过；mypy strict 17 个文件通过；**26 passed** |
| `./scripts/poc04_offline_gate.sh /tmp/finintel-poc04-script-check` | 0 | 生成 `MOCK_ONLY` 证据并从发布入口返回成功 |
| `./scripts/poc04_offline_gate.sh docs/development/poc/POC-04/evidence/stage-a-v1` | 0 | 生成最终证据及 `MANIFEST.sha256` |
| `shasum -a 256 -c MANIFEST.sha256` | 0 | 7 个证据文件全部 `OK` |

真实付费调用命令未执行，状态为 `NOT_RUN`。

## 5. 能力矩阵

| 能力 | 官方文档 | Mock HTTP/Fake | 真实账号/格式/耗时 | 真实质量 |
|---|---|---|---|---|
| ASR | DOCUMENTED | PASS | NOT_RUN | NOT_RUN |
| OCR | DOCUMENTED | PASS | NOT_RUN | NOT_RUN |
| Vision | DOCUMENTED | PASS | NOT_RUN | NOT_RUN |
| 结构化输出 | DOCUMENTED | PASS | NOT_RUN | NOT_RUN |

Mock Transport 只能证明请求形状和失败语义，不能证明 DeepSeek 当前实际返回完全一致。

## 6. FLOW-04/CAP-05 模拟结果

- 5 场、每场 10 个 30 秒分片 + 1 个 10 秒尾片，共 55 个分片。
- 全局 ASR 最大并发 8/8，单场最大 2/2。
- 54 个处理成功；1 个注入的永久失败明确标记 `MISSING`。
- 静默丢失 0；第 5 场显式缺口为 `210000–240000 ms`。
- 注入超时分片在第 2 次尝试成功。
- 预算等待期间录制侧全部完成，证明 AI 等待未反向阻塞录制。
- 观察到 10 个乱序完成事件和 6 个迟到完成事件；最终按真实分片序号/起点归档。
- Mock P50/P95 为 130/272 ms，低于配置门槛 90,000 ms；该数字不是 DeepSeek 延迟。

证据：`flow04-isolation.json`。

## 7. 样本与价格

合成 WAV 仅用于格式契约：

| 样本 | 时长 | 采样率/声道 | 大小 | SHA-256 |
|---|---:|---|---:|---|
| regular-30s.wav | 30,000 ms | 16 kHz / mono | 960,044 B | `40abc924dc63f75aafb2400bb99fd66741e22eb9ff2450973a18db53a06286ac` |
| tail-10s.wav | 10,000 ms | 16 kHz / mono | 320,044 B | `ee7bea4232762775f8fce9b3e27e4d3948c8ac6a45a87ca769f703d6eed0b448` |
| stereo-1s.wav | 1,000 ms | 16 kHz / stereo | 64,044 B | `ee1cb0c155d7c174f1f9b1d0bb4f10edd3f5aa06f0fe58bf698161e6cb784727` |

合成静音不含语音，不能用于 CER、口音、噪声、金融实体召回或校对质量结论。

文档快照价格：ASR 刊例 0.78 CNY/小时、限时折扣 0.39 CNY/小时；OCR 1.50 CNY/
1,000 页；Flash 高峰输入/输出 2/8 CNY/百万 Token，空闲 1/4 CNY/百万 Token。
价格为配置快照，真实运行必须重新核对供应商页面和账单。

## 8. 遗留风险与真实门槛

1. 真实 ASR、OCR、Vision、JSON mode 的账户权限、返回格式、耗时、限流和价格未验证。
2. AI-02 需要 60 段授权真实 30 秒音频和人工真值；校对需要 100 段标注原稿/真值。
3. AI-03 需要授权财经图表/公告样本及人工复核，清晰数值、不确定项和坐标锚点均需检查。
4. FLOW-04 模拟不替代真实 5 路录制/ASR；CAP-05 尾部、迟到和 90 秒目标仍需授权运行。
5. `BudgetLedger` 是 POC 内存账本；正式实现仍由 M0-06 使用 PostgreSQL 事务账本。
6. 一次真实 smoke 也会产生费用；任何请求结果未知必须先对账，禁止自动重发。

## 9. 迁移与回滚

POC-04 Stage A 未新增 Alembic Revision、数据库表、OpenAPI wire contract、正式 API 或
生产服务入口。回滚只需删除或回退 `poc/POC-04`、相关脚本和 POC-04 文档；不影响现有
数据库、采集、队列或产品运行时。

## 10. 结论与下一未阻塞任务

Stage A 在离线 Mock/契约范围通过，证据完整且可校验。POC-04 整体仍为
`IN_PROGRESS / MOCK_ONLY`，CAP-05、AI-01、AI-02、AI-03、FLOW-04 均不得标记正式通过。

下一道门槛需要用户明确给出真实付费授权信封：运行/日/月 CNY 上限、最大请求数、
授权引用、有效期、允许发送的音频与财经图片路径，以及是否允许一次最小 smoke。
