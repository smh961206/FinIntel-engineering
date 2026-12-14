# CAP-11 采集安全离线证据 V2

> 历史证据：ADR-033 已决定不支持平台短链。本目录保留短链能力删除前的实现与测试记录，
> 不再代表当前代码或当前验收范围。

本目录记录 2026-12-14 的 DNS 固定和 Chromium 受控出口增量。未使用真实平台账号、
Cookie、二维码、媒体或付费接口。

## 新增控制

- 短链默认使用固定地址 HTTPS 传输：解析全部公共地址并拒绝包含非公共地址的结果，
  实际连接只使用选中的一个地址，TLS 仍校验原主机名。
- Chromium 只通过 `127.0.0.1` 上的受控出口代理访问 HTTP(S)，禁用 QUIC 和 loopback
  bypass；代理逐目标重新执行地址校验、固定地址连接和逐跳重定向。
- 同一主机在 pin 有效期内复用已验证地址，避免校验后重新解析到私网。
- 短链探测只请求一跳、关闭自动重定向跟随，不发送 Cookie、Authorization 或代理凭证。
- 新增独立 CAP-11 短链入口 `python -m finintel_poc03.cap11_check`，只输出脱敏 origin、
  目标类型、跳转次数和 ID 哈希；输入只从 `0600/0400` 私有文件读取，避免短链 token
  进入 argv 或 shell 历史。

## 验证结果

- Host：Ruff、format、mypy strict 通过；pytest 为
  `201 passed, 7 skipped, 15 subtests passed`。跳过项均为宿主无 Playwright Chromium。
- Container：无网络、只读根、非 root、Chromium sandbox 开启，
  `208 passed, 15 subtests passed`；HTTP 和 HTTPS CONNECT 两种浏览器出口路径均实际执行。
- 最终 linux/arm64 镜像
  `finintel-poc03@sha256:9972443d8698a5d7ae38b78c3aca2e069c6bea624f261d89bbfd09f018ff9e79`
  经 Docker Scout 扫描 751 个包，High/Critical 为 0。
- Chromium 实际加载本地故障注入页面；DNS 解析器被要求只返回一次地址，若浏览器绕过代理
  二次解析则测试立即失败。
- 混合公网/私网解析结果在建立上游连接前失败关闭。

## 未验证

- 真实 B站/抖音短链跳转和真实平台浏览器后台网络，等待单独授权。
- linux/amd64、目标部署网络和长期运行。
- ADR-032 确认业务只处理公开目标，真实 403 不再是验收门槛；其失败关闭语义由离线
  契约和故障注入保证。

详细验收映射见
[`../../cap-11-security-validation.md`](../../cap-11-security-validation.md)。
