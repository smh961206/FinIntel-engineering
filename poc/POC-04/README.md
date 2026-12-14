# POC-04 DeepSeek ASR、Provider 能力与实时隔离

本目录实现 POC-04 的阶段 A：不调用真实 DeepSeek、不使用真实账号密钥、不宣称
ASR/OCR/Vision 质量通过。真实供应商探测必须取得单独的费用预算授权。

## 当前范围

- 官方文档快照：ASR、OCR、Vision、JSON Output、价格和并发限制版本化记录在
  `fixtures/provider-contracts.json`。
- Provider-neutral DTO 与 `DeepSeekClient`：ASR/OCR multipart、Vision 图像内容块、
  JSON mode、严格响应解析、HTTP 错误分类和 Retry-After。
- 预算保护：调用前按最坏可计费量预留，成功后按已确认用量估算结算；请求可能已发出但
  响应未知时标记 unknown，禁止自动再次付费，等待对账。
- FLOW-04 模拟：5 场、每场 30 秒分片和尾片，全局 8/单场 2 的 ASR 并发窗口；覆盖
  超时、乱序、迟到、预算等待和显式缺失，不静默丢稿。
- CAP-05 音频契约：16 位 PCM WAV、8/16/22.05/24/32/44.1/48 kHz、单/双声道、
  120 秒和 8 MiB 上限。

阶段 A 的 `PASS` 只表示本地 HTTP/Fake 契约和状态语义通过，不代表真实 API 可用、
供应商账单一致、ASR CER、OCR 正确率或图表 Vision 质量通过。

## 离线执行

```bash
./scripts/poc04_code_checks.sh
./scripts/poc04_offline_gate.sh /tmp/finintel-poc04-stage-a
```

离线门禁会生成：

- `summary.json`：总体 `MOCK_ONLY` 状态和下一道真实授权门槛。
- `provider-capabilities.json`：文档、Mock 契约、真实探测、真实质量四列分离。
- `contract-probe.json`：ASR/OCR/Vision/JSON mode 的脱敏请求形状。
- `audio-contract.json`：合成音频的格式、时长、大小和 SHA-256。
- `flow04-isolation.json`：并发、P50/P95、乱序、迟到、预算等待和缺失明细。
- `pricing-snapshot.json`：带来源和日期的 Decimal 价格快照。

测试命令不启动产品服务，不访问真实平台或供应商网络。

## 真实付费门槛

真实探测入口为 `python -m finintel_poc04.live_probe`，必须同时提供：

1. 用户批准的授权引用；
2. 单次运行、日、月 CNY 上限和请求次数上限；
3. 权限为 `0600` 的 DeepSeek Key 文件；
4. 已获准发送的 30 秒 PCM WAV 和财经图片；
5. 显式环境变量 `POC04_ENABLE_PAID_CALLS=1`。

入口只做四次 smoke 探测。AI-01 的真实账号、格式、耗时、价格、限流仍需账单和多次调用；
AI-02 需要 60 段真实 30 秒音频与人工真值；AI-03 需要授权的财经图表/公告样本和人工复核。
一次 smoke 不能把 `real_quality` 从 `NOT_RUN` 改为通过。

不要在命令行、日志或证据中写入 API Key、Cookie、签名 URL 或完整敏感响应。
