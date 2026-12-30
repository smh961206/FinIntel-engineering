# M0-F07-MAC · Mac 私网入口

## 定案前调研

2026-12-30 搜索 GitHub 的 tailscale、nginx、nginx-tests 官方仓库，核对未归档状态、提交、版本与测试。目标为只让本人的设备使用 HTTPS，同时保持登录、媒体及原回环服务。版本为阅读样本，不推断最新版。未引入第三方代码或新软件包。

- [Tailscale v1.84.0 Serve](https://github.com/tailscale/tailscale/blob/v1.84.0/ipn/ipnlocal/serve.go) 保留请求 Host、设置转发头并清除自报身份。[代理测试](https://github.com/tailscale/tailscale/blob/v1.84.0/ipn/ipnlocal/serve_test.go) 区分用户、带标签设备和 Funnel。使用本机已有客户端 1.106.7 提供私网 TLS，单用 Serve 时后端会拒绝外域及转发头。缺身份时拒绝，不使用公网入口。
- [NGINX 1.28.0 代理](https://github.com/nginx/nginx/blob/release-1.28.0/src/http/modules/ngx_http_proxy_module.c) 支持限定 Cookie 和重写属性。[专项回归](https://github.com/nginx/nginx-tests/blob/20fb80f537e41ac54a3eb4dd44138701a3fd13fd/proxy_cookie_flags.t) 覆盖 Secure、Strict 及已有属性。[维护记录](https://github.com/nginx/nginx/blob/release-1.28.0/docs/xml/nginx/changes.xml) 含 1.27.5 和 1.28.0。可复用现有 Web 镜像的 NGINX，额外一个轻量进程组，无需安装宿主代理。单用该代理缺少私网证书和设备身份。
- 现有 Web 对本机页面返回 200、对组网域名返回 421。API 只允许本机及受限局域网来源，拒绝转发头。本机匿名会话要求密码。直接改两套白名单会同时影响本地和 API。独立入口先校验用户、主机、协议和来源，再转换为已有回环契约，可单独撤回。

## 实施和验收

[ADR-341](../adr/ADR-341.md) 仅适用于本机个人组网。复用现有 Web 镜像，独立 Compose 项目 finintel-mac-tailnet。安全设置由 [NGINX 模板](../../deploy/tailnet/nginx.conf) 实现，部署通过[受控入口](../../deploy/tailnet/mac.py)。默认 Compose 和业务逻辑不变。

1. 按 COORD-P2 合入，使用主工程 Python 3.12 执行主线入口 baseline。以其摘要为基线，在任务树 run --resource deploy 下绑定交付号、目标 mac/web-tailnet 和主线入口 deploy。核实原服务不变及独立网关仅回环监听后按尝试号核销。
2. serve-baseline 核对实际模板、身份、绑定、强制密码和安全 Cookie。用新基线和目标 mac/serve 同样发布、核销。管理员需启用 HTTPS 证书。任何一步中断，先核实实际配置，不盲重试。只运行 Serve，不配置 Funnel。使用中保持 Mac 在线、Docker 运行、Tailscale 已连接。
3. 分别验收 HTTPS 证书、页面、匿名会话和跨设备访问。入口使用 Mac 的完整 MagicDNS 名，客户端需属于同一 Tailscale 用户且策略允许 TCP 443。每个浏览器单独用 FinIntel 密码登录。停用按 ADR-341，先核实目标再使用 tailscale serve --https=443 off，保留原服务、数据和全局证书设置。

2026-12-30 独立树经 coord.py run --resource unit 运行 python -B -m pytest -q -x scripts/test_mac_tailnet.py，使用本机 Web 镜像 2f765eba52e4 的 NGINX 和假后端，13 项通过，退出 0。包含拒绝错误身份、来源、主机与公网标识，转发 CSRF 和 Range，移除代理头及 Cookie 属性。Ruff、mypy 通过。合并回归与实际发布分别查 coord.py evidence 和 queue M0-F07-MAC。离线结果不覆盖真实证书、跨设备登录、SSE 和回放。

## M0-F07-SERVE · 2026-12-30 访问核验

交付 4（e93aad0d）合并树 13 项通过。第一次发布仅上线回环网关。网关使用模拟 Serve 请求头访问实际 Web，设置页和静态脚本 200，匿名会话要求登录，Cookie 同时有 Secure、HttpOnly、SameSite=Strict，未登录读取博主返回 401，其他来源及缺身份 403，错误主机 421。两次发布前的 Web 录制门禁均未见受保护对象，两次操作前后原九服务摘要相同。未切换生产、录制器或原 Web。

第二次发布时客户端报告未启用 Serve，等待管理员确认超时。随后核实 Serve 配置为空，按 aborted 登记。Mac 的完整主机名经 MagicDNS 解析成功，但 curl 直连 443 失败，原回环地址仍为 200。网关已运行不能证明 HTTPS 可用。

管理员须在[组网 DNS 页](https://login.tailscale.com/admin/dns)启用 HTTPS Certificates，确认设备域名进入证书透明度日志。也可使用本机 Serve 提示的官方启用页。无需 Funnel。签发前后分别核对 tailscale status --json 中的 CertDomains、tailscale serve status 和原入口。账号批准只解除证书前置，仍须在当前合入版本执行第二步发布。验证时保留系统证书校验，核对登录页和受保护 API、跨设备登录及回放。禁止将应用密码或其他设备会话转入检查脚本。不同设备的 TEST 访问另见[家庭服务器验收](M0-03/home-test.md)。

## M0-F07-HTTPS · 管理员启用后续接

2026-12-30 14:26（上海）复查，Mac 的 CertDomains 已包含本机完整 MagicDNS 名，原 Serve 配置为空。独立入口通过 serve-baseline，回环密码要求及会话安全标志有效。Web 录制门禁无受保护对象，录制器与首次发布相同。原主线已有其他交付，重新核实当前版本和九服务基线，仅为现有回环入口配置私网 HTTPS 443。保留已有本机 HTTP 地址和各设备独立登录。

证书资格不代表已开通。按 coord.py queue M0-F07-HTTPS 的 mac/serve 尝试核对实际发布，按 history 核对跨端匿名验证。验收要求包括可信证书、设置页 200、匿名会话强制密码、业务接口 401、错误来源 403、无 Funnel 和原录制器不变。Windows 监控和 TEST 由 HS-TAIL-WEB 分别记录。匿名验收不覆盖登录后的业务操作。
