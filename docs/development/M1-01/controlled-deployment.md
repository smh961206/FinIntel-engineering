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

## 2026-12-17 首轮平台验证记录

两个官方登录页均能经核验公网地址和 TLS 返回 HTTP 200。无直连容器通过独立出口访问。B站页面实际二维码容器为 login-scan__qrcode，已修正定位并在 8080 网页确认展示。用户反馈手机完成确认，但首次服务端会话失败，未保存授权。调整跳转与截图竞态处理，并记录后续失败所在阶段。抖音页面显示“请完成下列验证”，无法进入扫码，不尝试绕过。不能将网页可达、二维码出现或手机端确认视为授权复验通过。

### B站授权及重启复用通过

用户在手机确认后再次实测，网页显示授权已确认。原库只读状态核对出现 confirmed 和一份有效 VALID 凭据。无活动扫码时执行 `authcompose restart -t 12 collector`，再执行 `authcompose up -d --no-deps --no-build --pull never --wait --wait-timeout 90 collector`。两条命令退出 0。复验时间由北京时间 17:40:23 更新为 17:40:52，状态仍 VALID，未再次扫码。仅确认复验状态和时间，未读取或输出凭据。此结果取代首次扫码失败的当前状态。

### B站公开主页和房间核验通过

首次绑定返回 503。受控出口已交付官方空间身份接口，HTTP 200、来源与跨域凭据许可正确，但 Chromium 再读正文时报资源不可用。修复为在本次上下文暂存与精确端点及请求对象匹配的候选正文。等待浏览器完成，检查响应状态、无跳转、跨域许可、内容类型、业务码和目标 UID，任一不符均不接受。测试脚本覆盖允许和拒绝两种跨域情况。未落盘页面正文。

只读核实用户提供的主页身份匹配且有房间字段。再次重启 Collector 后授权仍 VALID。用户本人点击绑定并确认页面显示房间。原库只读核对 2026-12-17 17:45:51（北京时间）房间为 VERIFIED，标准房间号非空，无错误，最近一次检查为 OFFLINE。作品监控开、直播监控关，未启用录制。此结果只代表该次检查。

最终 `bash scripts/test_m101_gateway.sh` 退出 0，覆盖同请求跨域校验。backend 下 `uv run --offline --isolated --frozen --extra browser python ../scripts/m101_platform_browser.py` 退出 0，覆盖登录控件消失、拒绝验证画布及双平台离线流程。mypy 138 个文件通过。真实抖音授权及独立测试身份过期恢复仍待验。

## 2026-12-18 当前部署与验收

- 已在原本机环境部署 ADR-058 房间直查。确认无活动扫码后只重启 Collector，API、Collector 和出口均健康，8080 首页返回 200。北京时间 04:43:02 和 04:43:09，B站、抖音分别复验为 VALID，无需重新扫码。各有两个启用的绑定账号。抖音一条已核验、一条手填待核验。
- B站两个真实标准房间经原授权适配器只读直查，主播 UID、标准房间号均匹配，均为 OFFLINE。该次探测不更新页面检查时间、绑定或监控配置。合成 Chromium 确认直查仅请求一次房间接口。首次绑定复用已核验空间的房间候选，无号重查才读取空间。
- 手填验收入口为博主详情中尚未解析的 B站卡片。保存标准房间号或直播间直链后点击“重新查询”。归属通过即使未开播也应显示已绑定，关闭修改和重查入口。失败保留手填值并允许再查。临时 PG17 已覆盖上述状态和并发改号。两个真实 B站绑定均已锁定，本轮未改写它们来模拟手填。
- 早期异源子页面、出码和原生窗口交接问题保留为历史诊断。正式环境已有网页本人验证通道。业务途中触发后恢复原操作、真实开播变化仍待验收。定时监听和录制由 M1-02 负责。
- 已有独立测试身份。过期演练须隔离数据库、安装密钥、授权卷和浏览器上下文。仅由用户在官方客户端使测试会话失效并重新扫码，核对失效识别、并发单次扫码、失败回滚及重启复用。不得撤销主账号或用网络错误代替真实过期。

本次无前端、API 契约或数据库迁移。回退时还原本次服务端适配器、账号与房间解析变更，重启 Collector，保留已有房间来源和版本。

### 2026-12-18 04:49 北京时间 · 真实开播证据复核

只读核对本机账号与房间审计，未重新访问平台。一个抖音账号在 03:14:04、03:27:33、03:27:40 三次得到 `LIVE` 和 `VERIFIED`，绑定来源为 `DOUYIN_PROFILE`。另一个账号在 03:10:12 得到 `OFFLINE` 和 `UNRESOLVED`，03:39:09 手填后尚无重查记录。B站在 03:02:14 网络异常时保留 `VERIFIED` 并记录 `UNKNOWN`，03:02:31 恢复为 `OFFLINE`。

以上覆盖不同账号的单次状态识别。没有同一账号从未开播到直播中的证据，也无法从三次检查推断直播场次或长期地址变化。扫码会话超时不计入 AT-018 已登录凭证失效。
