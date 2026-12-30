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
