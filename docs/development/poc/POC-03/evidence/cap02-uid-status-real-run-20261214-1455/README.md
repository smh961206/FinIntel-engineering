# POC-03 抖音 UID 状态优先真实复验 · 2026-12-14

- 授权引用：`cap02-uid-status-user-20261214-1455`
- 授权窗口：`2026-12-14T14:55:12+08:00` 至 `2026-12-14T16:55:12+08:00`
- 决策：ADR-029
- 镜像：`finintel-poc03@sha256:eaf08955219f235198fb740a36c9a3498a74ff6851e6064a726df018302aae19`
- 平台：抖音
- 目标 `sec_uid`：
  `MS4wLjABAAAAz-Nssy-G6nNshJODTK3VpEpjWsH1pMHODDPexGS5K-D6EAo5iASK_qCGRb7M5Rbe`
- 平台请求：只读

## 结果

状态：`UNKNOWN`

- 前两张二维码过期；第三张扫码成功。
- 授权登录态校验通过，主页身份 `sec_uid` 与目标一致。
- 从首方主页资料取得数字主播 UID `1842377753107949`。
- 按数字 UID 请求首方直播状态成功返回 JSON，但响应中没有目标用户记录。
- 执行器按 ADR-029 将结果映射为 `SCHEMA_CHANGED`、`provider_state=UNKNOWN`。
- 没有足够证据判断目标已开播或明确下播，因此没有进入 reflow、`web/rid` 更新或
  `web/enter` 录制。
- 没有生成媒体文件，没有伪造 `NOT_LIVE` 或录制成功。

## 安全门禁

```text
docker scout cves --only-severity critical,high \
  local://finintel-poc03:uid-status-20261214-1455
exit=0
critical=0
high=0
medium=0
low=0
packages=751
```

## 数据处置

- 二维码、AES-256-GCM Storage State 和密钥已删除。
- 只保留脱敏主页身份、状态结果、错误码和请求遥测。
- 未记录 Cookie、密钥、`a_bogus` 值或签名媒体 URL。

## 解释边界

本次证明数字 UID 可从首方主页解析，但状态响应 Schema 或未开播空数据语义尚未确认。
不能把本次 `UNKNOWN` 外推为 `OFFLINE`，也不能据此声称 ADR-029 的真实链路已完整通过。
下一轮需要在不泄露原始响应的前提下，记录脱敏的顶层字段、数组长度和用户 ID 是否出现，
确认“空用户记录”是否代表明确未开播，再重新授权验证 reflow 与 HLS。
