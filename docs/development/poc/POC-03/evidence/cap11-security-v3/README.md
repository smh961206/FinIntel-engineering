# CAP-11 采集安全证据 V3

本目录记录 ADR-033 删除短链支持后的最终离线安全范围。未使用真实平台账号、Cookie、
二维码、媒体或付费接口。

## 当前控制

- 手动链接只接受平台规范 HTTPS 直链。
- B站 `b23.tv`、抖音 `v.douyin.com` 等短链在 DNS、HTTP、浏览器导航和媒体请求前拒绝。
- 已删除短链类型、短链域名、重定向解析器、专用 CLI 和对应真实测试要求。
- Chromium 继续经过 loopback 受控出口代理；代理拒绝混合公网/私网 DNS 结果并固定
  实际连接地址。
- HTTP 与 HTTPS CONNECT 两种浏览器出口路径都有本地故障注入测试。

## 验证结果

- Host：Ruff、format、mypy strict 通过；pytest 为
  `199 passed, 7 skipped, 17 subtests passed`。跳过项均为宿主无 Playwright Chromium。
- Container：无网络、只读根、非 root、Chromium sandbox 开启，
  `206 passed, 17 subtests passed`。
- 最终 linux/arm64 镜像
  `finintel-poc03@sha256:db0e7846de7315edf4ca6cfb50ae185a642c3df9edc4a6679dcd3cb7ce11b1da`
  经 Docker Scout 扫描 751 个包，High/Critical 为 0。
- linux/amd64 已在 arm64 Docker 主机上通过 QEMU 仿真验证：容器
  `206 passed, 17 subtests passed`，镜像 756 个包、High/Critical 为 0。详见
  `evidence/cap11-amd64-v1/`。
- 用户确认当前机器就是目标机器。宿主机、Docker bridge、公共 DNS/TLS 1.3、非 root
  只读容器和 UID/GID 10001 绑定卷写入通过；详情见 `evidence/target-environment-v1/`。
- 双平台真实浏览器后台网络已通过：B站目标与内容元数据 PASS；抖音目标与分页/视频元数据
  PASS；两者均使用本人扫码会话和受控固定地址代理，媒体请求被阻断且没有落盘。详见
  `evidence/cap11-real-browser-v1/`。

## 后续范围

CAP-11 已通过。原生 linux/amd64 性能、72 小时、磁盘写满和 Spool 长期背压属于
CAP-12/M5，不再阻塞 CAP-11。

真实 403 按 ADR-032 不是公开目标业务的验收门槛；其失败关闭语义由离线测试保证。

详细验收映射见
[`../../cap-11-security-validation.md`](../../cap-11-security-validation.md)。
