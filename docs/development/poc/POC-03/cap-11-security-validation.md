# CAP-11 采集安全验收记录

- 任务：POC-03
- 更新日期：2026-12-14
- 当前状态：`PASS`（POC-03 范围）
- 结论范围：离线安全控制、本地 Chromium HTTP/HTTPS 地址固定故障注入、既有真实授权撤销
  证据、macOS arm64 真实浏览器后台网络、linux/arm64 镜像安全扫描、linux/amd64 QEMU
  仿真兼容性、当前目标机器环境
- 后续范围：原生 amd64 性能、72 小时、磁盘写满和 Spool 长期背压归 CAP-12/M5
- 短链边界：ADR-033 决定不支持短链；B站/抖音短链在 DNS、HTTP、导航和媒体请求前拒绝
- 权限拒绝边界：ADR-032 取消真实 403 验收门槛；403 失败关闭语义继续由离线测试保证

## 1. 本轮收口内容

| 控制 | 实现 | 验收结果 |
|---|---|---|
| 规范直链 | 仅接受已确认平台的规范 HTTPS 直链；识别内容、直播、图文、文章或用户类型；拒绝不支持的路径 | PASS（离线解析测试） |
| 短链拒绝 | 不注册 `b23.tv`、`v.douyin.com` 等短链域名，不提供重定向解析器；短链在产生任何网络请求前失败 | PASS（B站、抖音短链拒绝测试） |
| 连接地址固定 | 每个目标一次解析全部 A/AAAA，任一地址为非公共地址即拒绝；浏览器实际连接只使用选中的已验证地址，TLS 继续校验证书主机名 | PASS（Chromium HTTP 与 HTTPS CONNECT 本地故障注入） |
| 会话访问范围 | 加密 Storage State 在验证、保存和浏览器恢复前，只保留当前平台的 Cookie 域与 HTTPS origin；跨域 Cookie/localStorage 被裁剪 | PASS（B站、抖音离线测试） |
| 凭证日志 | URL 只保留 origin 级脱敏信息；查询串、Cookie、Authorization、SID/Token 类字段不进入通用异常证据 | PASS（离线脱敏测试；既有真实日志未发现明文凭证） |
| 浏览器隔离 | 单平台独立 Context、阻止 Service Worker/下载/媒体资源；Chromium 统一经过仅监听 loopback 的受控出口代理，禁用 QUIC 和 loopback bypass | PASS（当前容器实际启动 Chromium 并验证同一主机不二次解析） |
| 恶意媒体 | 媒体响应头只接受安全 Content-Type；HLS 中间文件使用随机令牌和哈希名；非媒体字节必须探测与完整解码失败 | PASS（本地 FFmpeg/Fake HTTP 测试） |
| 平台写操作 | 静态门禁禁止关注、评论、点赞、私信等平台写操作 | PASS |
| 授权撤销 | 既有真实证据验证两平台主动撤销后旧状态为 `AUTH_EXPIRED`、不误判下播，重新扫码后恢复 | PASS（CAP-01 真实范围） |
| 真实浏览器后台网络 | 指定 B站/抖音公开目标使用本人扫码会话运行 Stage B3；目标身份匹配，元数据成功；Chromium 经受控代理，抖音 43 次解析/连接、0 拒绝、3 次正常连接重置被静默计数；媒体请求被阻断 | PASS |
| 403 失败关闭 | 403 映射 `PERMISSION_DENIED/PERMISSION_REVIEW`，不触发扫码、不判下播、不覆盖旧密文 | PASS（离线契约和故障注入；ADR-032） |
| 镜像漏洞 | 当前 linux/arm64 测试镜像执行 Docker Scout，扫描 751 个包 | PASS，High/Critical = 0 |

关键代码：

- `poc/POC-03/finintel_poc03/capture_security.py`
- `poc/POC-03/finintel_poc03/egress_security.py`
- `poc/POC-03/finintel_poc03/links.py`
- `poc/POC-03/finintel_poc03/platform_session.py`
- `poc/POC-03/finintel_poc03/live_recorder.py`
- `poc/POC-03/tests/test_capture_security.py`
- `poc/POC-03/tests/test_egress_security.py`
- `poc/POC-03/tests/test_links.py`

## 2. 实际验证命令

| 命令 | 退出码 | 结果 |
|---|---:|---|
| `.venv/bin/ruff check finintel_poc03 tests` | 0 | PASS |
| `.venv/bin/ruff format --check finintel_poc03 tests` | 0 | 51 files formatted |
| `.venv/bin/mypy` | 0 | 51 source files，无问题 |
| `.venv/bin/pytest -q tests/test_links.py tests/test_capture_security.py tests/test_egress_security.py` | 0 | 15 passed，2 skipped，9 subtests passed；跳过项为宿主无 Chromium |
| `.venv/bin/pytest -q` | 0 | 199 passed，7 skipped，17 subtests passed；7 个跳过项均为宿主无 Chromium |
| `./scripts/poc03_offline_check.sh /private/tmp/finintel-poc03-cap11-final-arm64-20261214` | 0 | 无网络、只读根容器：206 passed，17 subtests passed；Chromium HTTP 与 HTTPS CONNECT 测试实际执行 |
| `./scripts/poc03_stage_b_security_gate.sh /private/tmp/finintel-poc03-cap11-final-arm64-security-20261214` | 0 | 最终 linux/arm64 镜像扫描 751 个包，High/Critical = 0 |
| `POC03_PLATFORM=linux/amd64 POC03_IMAGE=finintel-poc03:amd64 ./scripts/poc03_offline_check.sh /private/tmp/finintel-poc03-cap11-final-amd64-20261214` | 0 | QEMU 仿真 linux/amd64：206 passed，17 subtests passed |
| `POC03_PLATFORM=linux/amd64 POC03_IMAGE=finintel-poc03:amd64 ./scripts/poc03_stage_b_security_gate.sh /private/tmp/finintel-poc03-cap11-final-amd64-security-20261214` | 0 | linux/amd64 镜像扫描 756 个包，High/Critical = 0 |
| `./scripts/poc03_target_environment_check.sh /private/tmp/finintel-poc03-target-env-20261214` | 0 | 当前目标机器：Docker bridge、公共 DNS/TLS 1.3、只读非 root 容器和绑定卷写入通过 |

宿主跳过项为未安装 Playwright Chromium；同一测试集在容器中实际执行并通过。

## 3. 验收对照

- 规范直链：内容类型、平台 ID、HTTPS、域名、userinfo、端口和路径边界已覆盖。
- 短链：ADR-033 明确不支持；测试证明 `b23.tv` 和 `v.douyin.com` 被直接拒绝。
- 恶意文件名/媒体：中间文件名生成化和恶意媒体解码失败已覆盖。
- 凭证日志：密文存储、repr 脱敏、异常 URL/Token 脱敏及既有真实证据未出现凭证。
- 浏览器会话隔离：Context 隔离、Service Worker/下载/媒体阻断、平台 session scope 和
  受控出口代理已覆盖；本地测试证明 Chromium 不进行第二次 DNS 解析。
- 授权撤销：既有真实主动撤销和重新授权验证通过。
- 访问范围：Storage State 只保留平台自身域，不携带第三方 Cookie/origin。
- 真实 403：ADR-032 在公开目标业务范围内不再要求构造真实受限目标；离线失败关闭必须保留。
- linux/amd64：功能兼容、依赖、Chromium 和容器安全配置已通过 QEMU 仿真。
- 当前目标机器：用户确认当前 macOS arm64 Docker Desktop 环境就是目标；bridge、DNS、TLS、
  非 root 只读容器和 UID/GID 10001 卷写入通过。
- 真实浏览器后台网络：B站和抖音目标身份、公开元数据和受控代理后台网络均通过；媒体
  请求被阻断且没有落盘。

短链不再需要真实平台授权或测试窗口。

## 4. 结论

本轮按 ADR-033 删除短链类型、短链域名、逐跳重定向解析器、专用 CLI 和真实短链验收要求。
规范直链导入保留；短链在产生任何网络请求前明确失败。通用 Chromium 固定地址出口代理
继续保留，用于保护规范直链、登录、采集和 API 后续连接。

本轮完成双平台真实浏览器后台网络验证，并按授权清理二维码、登录态和密钥。CAP-11 在
POC-03 范围标记 `PASS`。CAP-02 持续监控、AT-018 公开目标范围和最终证据审计均已完成，
POC-03 因此收口为 `PASSED`。原生 amd64 性能、72 小时、磁盘写满和 Spool 长期背压归
CAP-12/M5，不属于 POC-03 待完成门槛。
后续授权字段和执行步骤见
`docs/development/poc/POC-03/cap11-real-and-deployment-validation-plan.md`。
