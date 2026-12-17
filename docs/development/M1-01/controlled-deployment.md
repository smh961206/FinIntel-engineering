# M1-01 受控出口与本机授权验收

2026-12-17。依据 ADR-040、CAP-11、AT-018、AT-039/041。用户批准 0 元双平台授权实测和本机部署，自行填写博主主页。仅操作原 finintel-demo 项目。

## 安全边界

- backend/src/finintel/auth/egress.py、gateway.py 与 browser.py 分离浏览器和网络。Collector 只加入内部 database 网络，浏览器上下文保持离线，屏蔽 Service Worker 和 WebSocket。仅将允许的 GET 经独立 Unix 套接字送出。出口无数据库、平台密钥或 API 授权卷。每次请求使用固定平台域名和限定路径，禁止自动重定向，检查整组地址，数字地址直连，使用原主机名校验证书，核对实际 TCP 对端再送出请求。
- 每次请求最多 32 KiB，响应正文最多 6 MiB，出口并发 12，超时 10 秒。使用锁文件已有的 h11 0.16 解析响应，现已声明为直接依赖。静态脚本、样式及字体禁转入和转出 Cookie。拒绝非 200、压缩响应、未批准方法和路径。拒绝及超时可能导致页面功能不完整。未对平台安全验证作自动处理。
- entrypoints/auth_collector.py 显式选择私有出口。scan_sessions.py 仅记固定失败阶段，不保留平台原始异常。临时授权图片仍在内存中。默认 compose.yaml 未切换。deploy/auth.compose.yaml 仅供已批准的本机 arm64 环境，沿用受限 seccomp、非 root、只读根目录、禁提权、丢弃 capabilities 和 Chromium 沙箱。deploy/auth-local.compose.yaml 仅供开发机使用，挂载本次源码和构建结果，均只读。后续更改工作区文件需要重新验收。
- 只在 127.0.0.1 发布 8080。核对运行模式 auth，采集、付费和远程访问均关闭。七项服务健康，Collector 无默认 IPv4 路由。保留原演示环境的数据和密钥目录，该目录在系统临时路径，清理前必须妥善保存原密钥和数据。

## 启动与回退

原项目无运行容器，保留 pgdata 卷。先只读核对 m101_0003、1 位博主、0 个平台账号和 0 份授权。执行 pg_dump -Fc 和 pg_restore -l，均退出 0，仅检查归档目录，未执行还原。没有正式库迁移。以下命令使用原 FININTEL_DATA_DIR、FININTEL_SECRET_DIR，FININTEL_PUBLIC_ORIGIN 和 FININTEL_ALLOWED_ORIGINS 均指向本机 127.0.0.1 的 8080。请勿将默认 secrets 目录当作演示实例的密钥目录。

```bash
authcompose() {
  docker compose -p finintel-demo --env-file .env.example -f compose.yaml \
    -f deploy/auth.compose.yaml -f deploy/auth-local.compose.yaml "$@"
}
authcompose up -d --pull never --no-build --no-deps --wait db auth-egress
authcompose run --rm --no-deps --pull never -T recover
authcompose up -d --pull never --no-build --no-deps --wait worker scheduler collector api
authcompose up -d --pull never --no-build --no-deps --wait web
```

本次上述命令均退出 0。仅在已确认库版本及无运行任务的本机执行启动恢复。回退前核查进行中扫码、授权等待任务及回执。停止授权 Collector、API 和出口，移除两个授权叠加配置，用原镜像重建默认模拟 Collector、API、Web，保留数据库与授权卷，不做降级、撤销或还原。若要求恢复本次开始前的停机状态，则停止本次启动的服务。

## 离线验证

- `bash scripts/test_m101_gateway.sh` 首次因 Docker 创建了未启用的隧道网卡而中止。改为检查无路由和非回环接口均关闭。重跑退出 0。network none 下真实沙箱 Chromium 经 Unix 套接字、回环 TCP 和临时证书访问合成站点。先确认默认拒绝回环，仅在本测试内替换地址许可与测试信任，未替换实际对端。多条合成 Cookie、302 拒绝、出口关闭不回退均通过。
- backend 下 `.venv/bin/pytest -q tests/test_auth_{tls,egress,gateway}.py` 退出 0，42 项通过。新增 test_auth_gateway.py，共用 m101_certificate.py。非集成回归 `.venv/bin/pytest -q -m 'not integration'` 退出 0，159 项通过，46 项未选，Starlette 测试客户端有弃用提醒。
- apps/web 下 `pnpm build` 退出 0，主包约 818 kB 有体积提醒。
- backend 下 `MYPYPATH=tests:tests/integration:../scripts uv run --offline --isolated --frozen --extra browser mypy src tests ../scripts/m101_{joint,platform_browser,platform_fixture,compose_collector,gateway_check,sandbox}.py` 修正字典标注后退出 0。Ruff check 与 format --check 在 9 个变更文件均退出 0。根目录 `M101_JOINT=1 bash scripts/test_m101_db.sh` 退出 0，临时 PG17 9 项及浏览器联合 2 项通过。

## 真实平台进展

两个官方登录页均能经核验公网地址和 TLS 返回 HTTP 200。无直连容器通过独立出口访问。B站页面实际二维码容器为 login-scan__qrcode，已修正定位并在 8080 网页确认展示。用户反馈手机完成确认，但首次服务端会话失败，未保存授权。调整跳转与截图竞态处理，并记录后续失败所在阶段。抖音页面显示“请完成下列验证”，无法进入扫码，不尝试绕过。不能将网页可达、二维码出现或手机端确认视为授权复验通过。

### B站授权及重启复用通过

用户在手机确认后再次实测，网页显示授权已确认。原库只读状态核对出现 confirmed 和一份有效 VALID 凭据。无活动扫码时执行 `authcompose restart -t 12 collector`，再执行 `authcompose up -d --no-deps --no-build --pull never --wait --wait-timeout 90 collector`。两条命令退出 0。复验时间由北京时间 17:40:23 更新为 17:40:52，状态仍 VALID，未再次扫码。仅确认复验状态和时间，未读取或输出凭据。此结果取代首次扫码失败的当前状态。

### B站公开主页和房间核验通过

首次绑定返回 503。受控出口已交付官方空间身份接口，HTTP 200、来源与跨域凭据许可正确，但 Chromium 再读正文时报资源不可用。修复为在本次上下文暂存与精确端点及请求对象匹配的候选正文。等待浏览器完成，检查响应状态、无跳转、跨域许可、内容类型、业务码和目标 UID，任一不符均不接受。测试脚本覆盖允许和拒绝两种跨域情况。未落盘页面正文。

只读核实用户提供的主页身份匹配且有房间字段。再次重启 Collector 后授权仍 VALID。用户本人点击绑定并确认页面显示房间。原库只读核对 2026-12-17 17:45:51（北京时间）房间为 VERIFIED，标准房间号非空，无错误，最近一次检查为 OFFLINE。作品监控开、直播监控关，未启用录制。此结果只代表该次检查。

最终 `bash scripts/test_m101_gateway.sh` 退出 0，覆盖同请求跨域校验。backend 下 `uv run --offline --isolated --frozen --extra browser python ../scripts/m101_platform_browser.py` 退出 0，覆盖登录控件消失、拒绝验证画布及双平台离线流程。mypy 138 个文件通过。真实抖音授权及独立测试身份过期恢复仍待验。

## 尚未验收的条件

- 抖音本人验证必须由用户在官方页面进行。当前服务没有人工操作官方验证页的通道，不向前端传送验证画布或将其当成二维码。不能将网页授权失败记作用户未开播，也不能通过导入个人浏览器凭证解决。
- 独立测试身份的过期演练须与现有授权隔离，避免替换当前唯一有效凭据。使用独立临时数据库、安装密钥、授权卷和浏览器上下文，仅由用户扫码。用户在官方客户端让测试会话失效后，确认官方明确失效、并发请求仅创建一个待扫码会话、重登前旧状态保留、重登后复验和跨进程复用。网络异常、权限拒绝或本地删除均不算真实过期。
- 本轮未修改当前博主的直播监控开关，未使用主账号做失效试验。该次开播检查结果不会自动更新。

用户确认暂无独立测试账号，过期恢复保留待验。抖音维持当前安全限制，用户仅同意后续单独审查隔离浏览器中的本人操作方案，未启用新交互或扩大访问范围。

后续[独立方案审查](../../adr/ADR-049.md)已完成，隔离窗口仍为候选，未批准实施或实测。
