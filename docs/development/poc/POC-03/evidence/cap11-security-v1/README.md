# CAP-11 采集安全离线证据 V1

> 历史证据：ADR-033 已决定不支持平台短链。本目录保留短链能力删除前的记录，不再代表
> 当前代码或当前验收范围。

本目录记录 2026-12-14 CAP-11 安全控制收口。未使用真实平台账号、Cookie、二维码、媒体或
付费接口。

## 验证结果

- 平台 Storage State 在浏览器使用前裁剪跨域 Cookie 和 localStorage。
- 短链最多 5 跳，每跳重新校验 HTTPS、平台域名、端口、路径和公共地址，且不自动携带凭证。
- URL、查询串、Cookie/Authorization/SID/Token 类文本统一脱敏。
- 媒体 Content-Type 不允许 CR/LF 或参数注入；HLS 中间文件名只使用随机令牌、哈希和
  白名单后缀。
- 非媒体字节经 ffprobe 和 FFmpeg 完整解码均失败，不会作为有效媒体通过。
- 无网络、只读根、非 root、Chromium sandbox 容器内完整回归为
  `168 passed, 15 subtests passed`。
- 当前 linux/arm64 镜像扫描 751 个包，Docker Scout High/Critical 为 0。

## 未验证

- 真实 `403 PERMISSION_DENIED` 目标与独立可撤销测试身份。
- 真实短链跳转、浏览器后台网络和 DNS 重绑定链路。
- linux/amd64、长期运行和部署网络环境。

详细命令、验收映射和限制见
[`../../cap-11-security-validation.md`](../../cap-11-security-validation.md)。
