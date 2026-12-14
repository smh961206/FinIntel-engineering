# CAP-11 真实浏览器与目标部署网络验证计划

- 任务：POC-03
- 状态：`TARGET_AND_REAL_BROWSER_VERIFIED_LONG_RUN_PENDING`
- 日期：2026-12-14

## 1. 真实平台浏览器后台网络

2026-12-14 授权窗口 `cap11-browser-bg-20261214-1659` 内已完成 B站和抖音验证。目标身份均
匹配，公开元数据通过受控代理读取，媒体请求被阻断且落盘为 0。证据见
`evidence/cap11-real-browser-v1/`。

该项会访问真实平台页面与首方 API，必须在用户明确授权后执行。需要提供：

- 平台：B站、抖音，或明确只测试其中一个；
- 目标主页/直播间规范直链；
- 允许使用的本地加密登录态，或是否允许重新扫码；
- 开始时间、结束时间和时区；
- 每个目标最多页面数、作品探测数和最长执行分钟数；
- 是否允许页面加载登录、主页、作品和公开元数据请求；
- 确认禁止媒体下载、平台写操作、验证码绕过、DRM 或访问限制绕过；
- 新 `approval_reference`。

执行时只使用现有公开目标路径：

1. 从加密 Storage State 启动 Chromium；
2. 强制经过 loopback 受控出口代理，禁止 QUIC 和 loopback bypass；
3. 记录总请求数、代理拒绝数、按 host 脱敏的请求类别和 DNS pin 次数；
4. 验证没有浏览器连接绕过代理，混合公网/私网解析直接失败关闭；
5. 阻止媒体、下载、Service Worker 和平台写操作；
6. 正常结束或失败后删除临时状态和媒体。

该验证不测试短链；短链按 ADR-033 不支持。

## 2. 目标部署网络

用户于 2026-12-14 确认当前机器即为目标机器。已实际验证：

- macOS 26.7.3、Darwin arm64、8 CPU、16 GiB 内存；
- Docker 29.10.1，Linux arm64 server，8 CPU、约 7.75 GiB；
- 未设置 HTTP/HTTPS/ALL proxy；
- Docker bridge 可解析公共目标，TLS 1.3 请求成功；
- UID/GID `10001:10001`、只读根、cap-drop ALL、no-new-privileges；
- 绑定卷以 UID/GID 10001 写入并读回成功。

证据见 `evidence/target-environment-v1/`。

仍适用于其他目标机器的信息，在当前机器迁移时需要重新提供：

- 目标宿主机操作系统、CPU 架构和内核版本；
- 是原生 linux/amd64、linux/arm64，还是仿真环境；
- Docker/Compose 版本和可用的 Buildx builder；
- 出站 DNS、IPv6、HTTP/HTTPS proxy 和证书检查策略；
- 防火墙、NAT、容器网络和允许访问的平台域名类别；
- 数据卷文件系统、UID/GID 映射和原子 rename 能力；
- Chromium sandbox/seccomp 可用性；
- 目标是否需要远程访问；远程模式仍要求 TLS 和认证；
- 可执行窗口、数据处置和回滚方式。

在目标环境可重复执行：

```bash
POC03_PLATFORM=<linux/amd64|linux/arm64> \
  ./scripts/poc03_offline_check.sh <evidence-dir>

POC03_PLATFORM=<linux/amd64|linux/arm64> \
  ./scripts/poc03_stage_b_security_gate.sh <security-evidence-dir>
```

随后在独立授权窗口执行真实浏览器后台网络验证，并记录代理、DNS 和网络隔离证据。

## 3. 当前结论

- linux/amd64 QEMU 功能兼容已通过，原生性能和长期运行未验证。
- 真实平台浏览器后台网络已通过。
- 当前目标机器的 Docker bridge、DNS/TLS、容器权限和卷写入通过。
- 72 小时、磁盘写满和 Spool 长期背压仍未验证。
- CAP-11 在 POC 安全范围标记 `PASS`；长期压力归 CAP-12/M5。
