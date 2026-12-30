# 安全架构 · V1.0 已确认（保留 POC）

## 威胁模型及信任边界
单用户不等于无鉴权。威胁包括恶意网页/媒体/逐字稿注入、浏览器会话窃取、DNS rebinding/SSRF、局域网访问、恶意依赖、备份泄漏、AI 越权及预算滥用、磁盘耗尽。默认信任本机操作者及宿主机管理员；Docker 不是抵抗恶意宿主机的边界。服务不处理平台账号之外的第三方私密内容。访问权不自动等于下载或长期保存权，遵守平台条款及授权。

ADR-015 于 2026-12-14 修订：平台采集不设请求次数、媒体字节预算或 CDN 主机白名单。
平台授权约束账号、目标内容和测试时长；媒体 URL 只能由已授权平台 adapter 从官方页面/API
取得，并继续执行 TLS、公共地址、DNS rebinding、重定向、超时和资源安全校验。AI/金融付费
调用的费用预算与工具权限交集不受此修订影响。POC-03 的 B2/B3 使用共同授权信封；正式产品
使用用户添加监控目标和平台凭证形成的持续授权，不要求逐次测试审批。

ADR-021 要求正式 Collector 先复用有效加密凭证，只在缺失、过期或不可解密时单飞扫码。
通用角色不得读取 `platform_credentials.ciphertext`。授权改由 [Collector 专用通道](platform-session-lifecycle.md)处理，角色与授权事务分别见 `m101_0001` 和 `m101_0003`。

| 边界 | 控制 | 验收 |
|---|---|---|
| 浏览器→Gateway | 默认仅 loopback，ADR-035 允许显式指定私有 IPv4 并强制密码；[ADR-341](../adr/ADR-341.md) 允许 Mac 个人组网独立 HTTPS 入口，强制密码及同账号；Host allowlist；同源无通配 CORS | SEC-01 |
| Gateway→API | 仅信任内部 gateway；不接受伪造转发头；session + CSRF | SEC-02 |
| API→媒体 | 按ID授权、Range/路径检查、reader hold，不直接暴露目录 | SEC-03 |
| Collector→平台 | 独立 context、用户授权、限频、仅可读请求 | SEC-04 |
| Worker→外部 | adapter/工具注册、受控 HTTP、出站安全；AI/金融付费调用保留费用预算 | SEC-05/06 |
| 所有进程→DB | 运行角色非owner/非superuser；权限最小化 | SEC-07 |
| 备份/日志 | 加密或受保护目录；独立密钥；脱敏 | SEC-08/09 |

## 访问控制
本地无密码模式仍要求 GET /session 发放短时同源会话，HttpOnly、SameSite=Strict，HTTPS 时 Secure，随机高熵 token，服务端仅存 digest，闲置30分钟/最长12小时候选，可配置。密码模式采用 Argon2id（成熟库，参数基于机器 POC），失败限速且无账号枚举，登录后旋转 token；退出、改密码、恢复时撤销会话。所有写接口包括登录/退出需 CSRF、Origin/Host校验，幂等回执不含凭证；不以 X-Forwarded-For 判断是否可免密码。GET session/health/二维码不缓存；二维码仅授权会话可读，短时过期，禁止日志/备份。SSE 同源 cookie；过期/撤销后关闭流，客户端重新鉴权。无密码仅在固定 localhost 监听且 Host 验证通过。[访问配置](../../backend/src/finintel/config/models.py)拒绝 `remote_enabled=true`。私有局域网使用独立开关。

ADR-035 的可信局域网 HTTP 例外于 2026-12-18 经用户批准，取代 12 月 17 日暂缓决定。标准 Compose 仍仅发布本机回环端口；例外须显式启用，绑定单一指定 RFC1918 IPv4、精确 Origin，并强制本机和局域网密码。未启用例外时局域网仍要求 HTTPS 和 Secure Cookie。

## 密钥与凭证
平台 Storage State、供应商 key 使用 AES-256-GCM，随机 96-bit nonce（同 key 不重用），AAD 绑定安装/记录/用途/版本，保存 ciphertext、nonce、key_id、format_version；认证失败不返回明文。平台/供应商/会话密钥独立，文件挂载只读；平台 key 仅 collector；供应商 key 仅 API 配置管理与 worker；session key 仅 API。API 写入平台授权控制任务而不是读取 Cookie。禁止在 URL、环境变量值、日志、SSE、导出、LLM 输入或异常堆栈泄露。首次部署生成随机密钥，非默认；权限 0400/0440，宿主机和容器 UID/GID 可读性 POC。密钥轮换：新增 key_id→双读单写→批量加密迁移→验证备份可恢复→退役旧 key；密钥丢失需重新授权，不能破解密文。配置界面只显示 masked、状态、验证时间。备份密文与密钥分别存储；不要把 secrets 目录打入普通备份。平台退出删除本地会话并使新授权请求停止，不宣称已撤销平台服务端权限。

## 平台资源换域

按 [ADR-145](../adr/ADR-145.md)，B 站授权或空间页引用的脚本、样式、字体、图片与双平台头像使用匿名 GET 出口。每跳重新构造请求，丢弃 Cookie、Authorization、Referer 和响应 Set-Cookie。抖音原生页面继续使用浏览器来源隔离，直播间动态模块不按 CDN 后缀筛选。双平台 HLS 清单可跨域引用和跳转，逐跳检查同下。携带凭证的官方 API、扫码身份和本人验证保留专用操作约束。后续视频和图文采集沿用资源与凭证分离原则。

## SSRF 与恶意内容
导入链接由对应平台 adapter 解析，拒绝伪造平台身份和 `file`/`data`/`gopher` 等协议；ADR-015
取消平台页面、API 与 CDN 主机白名单，但每个实际连接仍解析全部 A/AAAA，拒绝
loopback/private/link-local/metadata/保留地址及 IPv4-mapped IPv6，并把已验证地址固定到实际
连接（TLS 仍校验原主机名），防止 DNS rebinding。搜索网页 fetch 继续执行同等公共地址检查；
不能将用户任意 URL 直接交给 FFmpeg。对 HLS manifest 中每个子资源、相对路径和重定向逐跳
校验。限制时长、重定向、解压倍率和请求/响应超时；字节上限仅用于非平台采集的受控 fetch，
不作为平台媒体请求预算。下载文件独立临时目录、禁止路径穿越/符号链接逃逸；FFmpeg argv
不用 shell，仅允许 HTTP/HTTPS，非root、资源受限且只连接受控 loopback 中继。Chromium
使用非root及验证的 sandbox/seccomp，不使用 privileged、host network、Docker socket 或公网
CDP/VNC。Playwright 官方容器安全说明见 https://playwright.dev/python/docs/docker 。

Markdown 禁止原始 HTML、危险 URL 和脚本；渲染前消毒，链接 rel=noopener noreferrer；CSP 本地资源，Monaco worker 例外须最小化及测试。外部页面/媒体/提示词输入全部非可信数据，不改变 tool policy、预算、运行权限。Tool Registry 拒绝未知名称/任意执行；UI 显示来源和限制。预算预留与调用限额独立于模型。知识库问答不搜索互联网，但云模型仍接收必要片段，应在 UI 提示。

## 供应链与安全响应
三个参考仓库固定 commit、逐文件许可及 NOTICE，禁止无审计整库复制；依赖 uv/pnpm 锁文件、镜像 digest、SBOM，CI secret scan + pip/npm 审计 + 镜像扫描；高危可利用漏洞阻断发布，例外有 ADR、负责人和到期日。真实测试不得自动读取用户环境密钥；失败日志只留脱敏分类。异常泄漏时停相关进程、撤销/轮换凭证、隔离备份、保全脱敏审计并记录影响范围。

## 本地会话与请求校验

- 本地 Session token/CSRF 只以摘要进入 `finintel.local_sessions`。Cookie token 使用
  active Session key HMAC，并携带 `key_id` 支持 keyring 轮换。
- 无密码 local mode 仍发 authenticated local session；password mode 使用 Argon2id，
  连续 5 次失败后持久限速 300 秒。Cookie 为 HttpOnly、SameSite=Strict，HTTPS 才 Secure。
- login/logout 与业务写接口必须同时通过精确 Origin、Session-bound CSRF 和 Host allowlist。
  `Forwarded`、`X-Forwarded-*`、`X-Real-IP` 在 API 边界直接拒绝，不用于来源信任。
- [API 入口](../../backend/src/finintel/main.py)在启动阶段装配业务路由。[SSE](../../backend/src/finintel/runtime/api.py)认证连接并默认每两秒复查会话，失效时结束流。部署环境和真实业务就绪另行核对。
