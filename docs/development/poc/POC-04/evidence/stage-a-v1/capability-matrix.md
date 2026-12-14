# POC-04 Stage A 能力矩阵

生成时间：2026-12-14T11:28:21.381780+00:00

## 状态边界

- 官方文档快照：已核对（`2026-12-14`），版本 `1.0.0`。
- 离线 HTTP/Fake 契约：通过。
- 真实 DeepSeek 调用：**NOT_RUN**。
- ASR/校对、OCR、Vision 的真实质量：**NOT_RUN**。

本报告不能把 Mock Transport 结果当作供应商账号、计费、限流或识别质量证据。

## 配置价格快照

| 能力 | 计费单位 | 当前配置值 | 备注 |
|---|---|---|---|
| ASR | CNY/小时 | 0.78 | 限时折扣价 0.39 |
| OCR | CNY/1,000 页 | 1.5 | 按成功页数 |
| Flash 高峰输入/输出 | CNY/百万 Token | 2/8 | 未命中/输出 |
| Flash 空闲输入/输出 | CNY/百万 Token | 1/4 | 未命中/输出 |

价格来自版本化快照，不硬编码到 adapter；真实探测仍须核对当天账单与价格变更。

## 能力矩阵

| 能力 | 文档 | Mock HTTP 契约 | 真实账号探测 | 真实质量 |
|---|---|---|---|---|
| ASR | DOCUMENTED | PASS | NOT_RUN | NOT_RUN |
| OCR | DOCUMENTED | PASS | NOT_RUN | NOT_RUN |
| Vision | DOCUMENTED | PASS | NOT_RUN | NOT_RUN |
| JSON 结构化输出 | DOCUMENTED | PASS | NOT_RUN | NOT_RUN |

## FLOW-04 Mock 隔离结果

- 5 场录制侧分片：55；AI 终态：55；
  显式缺失：1；静默丢失：0。
- 全局 ASR 最大并发：8/8；
  单场最大并发：2/2。
- 报告 P50/P95：130/272 ms，
  门槛 90000 ms，结果：PASS。
- 预算等待期间录制是否完整推进：True。
- 乱序/迟到分片：10/6。

这是毫秒级合成时序模拟，只证明状态与资源边界可测；不能替代真实 5 场或 60 段真实音频。
