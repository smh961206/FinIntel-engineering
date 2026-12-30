# M0-03 · 家庭服务器 Docker TEST

当前唯一开发主线为 [home-dev 的 master](../HS-07-08.md)。CI 接收库、共享 TEST 和开发工作树彼此独立。下文的固定提交、镜像和手工检查命令记录首次部署。

核对当前体验版本时，按 [CI2 自动更新说明](../HS-07-08-CI2.md) 查看最近一次 ready 事件，核对 Web 工作目录中的完整提交号及各服务实际镜像。后续出现 pinned 时仍保留原验收版。出现 pending 或 unknown 时先核实现场，不能仅凭主线或 CI 版本判断更新成功。

## 从 Mac 验收

浏览器访问 [TEST](http://localhost:18080/)，顶部应显示橙色「TEST · 测试环境」。使用 localhost 区分现有 127.0.0.1 业务入口，避免同主机不同端口共用 Cookie。仅有 WSL 和 Mac 的回环监听。初次接入使用独立 SSH 隧道，未修改系统登录项。休眠、重启或网络断开后，先核实监听者和页面标识。仅在监听消失且端口空闲时，由 Mac 端重连。

```sh
ssh -fNT -M -S "$HOME/.ssh/hs-mux/finintel-test-18080" -o BatchMode=yes -o StrictHostKeyChecking=yes -o ExitOnForwardFailure=yes -o ForwardAgent=no -o ControlPersist=no -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -L 127.0.0.1:18080:127.0.0.1:18080 home-dev
curl --noproxy '*' -fsS http://localhost:18080/healthz
```

## 首次部署与复查记录

固定业务基线 `df96a50dbd04ec46b8ad028dea44cd31360fbbce`，从已接收的 Git 对象导出，额外纳入本次 [Web 构建修复](../../../deploy/docker/web.Dockerfile)、[TEST 覆盖配置](../../../deploy/test.compose.yaml)和[测试标识](../../../deploy/nginx/test.conf)。未自动跟随开发分支更新。镜像以实际摘要复核，不能仅凭标签判定版本。短摘要为 Web `0c7fa7a0d69b`、应用 `d0f6dc96e33b`、采集器 `307fba4a59e0`、PG `5b07d56d9dff`。

在 home-dev 的 Bash 中用下列命令只读复查。不要在交互副本内直接启动整栈。

```bash
(
  set -eu
  test "$(docker context show)" = rootless
  base="$HOME/.local/share/finintel-test"
  cd "$base/df96a50dbd04ec46b8ad028dea44cd31360fbbce"
  export FININTEL_PORT=18080 FININTEL_IMAGE_TAG=test-amd64-df96a50dbd04
  export FININTEL_DATA_DIR="$base/data" FININTEL_SECRET_DIR="$base/app-keys" TEST_DB_SECRET_DIR="$base/pg-keys"
  compose_test() {
    docker compose -p finintel-test --env-file .env.example -f compose.yaml -f deploy/test.compose.yaml "$@"
  }
  compose_test config --quiet
  compose_test ps --all
  curl --noproxy '*' -fsS http://127.0.0.1:18080/api/v1/health
)
```

本轮使用 Rootless Docker 29.10.2 和 Compose 5.8.1。首次空库使用 `scripts/init_local_secrets.py` 在独立的 0700 目录生成测试凭据。仅数据库初始化所需的五份文件在 PG 目录另有只读副本。通过无网络的临时容器给两组文件分别设置容器 UID 999 和 10001，权限 0400，应用数据子目录归 10001。保留现有测试密钥和 `finintel-test_pgdata` 卷，禁止重复初始化。未读取生产配置或挂载正式媒体。

## 验收记录

| 项目 | 实际验证及结果 |
| --- | --- |
| 构建 | 六个锁定基础镜像拉取成功。原始 Web 构建在 BusyBox 升级后因 klogd 占用 GID 101 失败。改为升级前预留 Nginx 用户组，构建时断言 101:101。随后 `pnpm build` 暴露仓库外层输入缺失，补入接管客户端、生成声明及设计变量，保留严格类型检查。三个目标的 `docker buildx build --platform linux/amd64 --load` 最终均退出 0。运行中 UID:GID 为 101:101，构建输入未进入静态服务目录。 |
| DEP-02 | 新实例启动前同名容器、卷、网络均为空。先单独启动 db，再执行 migrate。PG 17.12 提供 vector 和 pg_trgm，四类录制表均为空。migrate、recover 退出 0。API、两个批处理 Worker、Worker、Scheduler、Collector、数据库、Web 共 8 个常驻服务健康，首次复查重启次数均为 0。 |
| DEP-03、SEC-09 的本轮子集 | 通过 `docker inspect` 核对项目卷、挂载目录、只读密钥、应用只读根、端口与运行配置。应用密钥映射为 10001:10001:400。数据库、前端内部网和 egress 均为 internal。仅 Web 发布到 127.0.0.1:18080，API 与数据库无宿主端口。未做全镜像漏洞扫描。 |
| 录制保护 | Web 首次上线前在 TEST 内复用与主线相同的 `scripts/check_live_recovery.py`，只将模块的 PROJECT 指向 finintel-test，执行 `main()` 的 `--service web`，退出 0。无受保护对象。通过 `compose_test up -d --no-deps --no-build --pull never --wait web` 启动，采集器 ID、启动时间、重启数、挂载未变。默认脚本指向 finintel-demo，不能代替 TEST 检查。 |
| SEC-01、SEC-02 | Mac 通过隧道调用 `scripts/m003_http_check.py` 的 `local_checks` 退出 0。Host、伪造代理头、跨站写入和缺失 CSRF 分别收到 421、400、403、422，正常退出会话通过。 |
| 业务 | 健康检查返回 `ok:m109_0001`、`ready:fake`，真实采集、付费、远程均关闭。复用 `scripts/m004_integration_check.py` 的任务函数发送合成任务，第一次执行成功，同幂等键再提交返回同一 ID，库中仅一条 SUCCESS。独立 Chrome 沙箱实测首页和任务中心显示 TEST，页面异常数为 0。 |

## 交接与回退

本轮只验证独立 Fake 环境。自动更新、重启后的数据持久性、版本回退、真实平台、真实录制与付费、长稳及完整发布门禁均未验收。未覆盖历史 CI 失败项。首次部署无前一 TEST 版本，撤回访问时只关闭本轮独立隧道，保留卷和密钥。后续服务切换需先持有本环境部署锁，复查实际目标、录制和 Worker 门禁，按服务更新并保留回退版本。[生产发布规则](../../architecture/deployment.md)继续独立执行。

## 2026-12-30 个人组网接入复核

M0-F07-SERVE 与 Windows 运维任务 HS-TAIL-WEB 协作。Mac 通过配对的 home-dev 核实 TEST 八个常驻服务健康，应用只在 WSL 回环 18080 监听。首页有 TEST 标识，健康接口返回 Fake、关闭采集、付费和远程开关。匿名回环会话自动登录，不能直接转发给整个组网。旧转发已断开，经确认本地端口和独立控制套接字空闲后按上文恢复，Mac 实测 TEST 标识可见。

Windows 侧维护 Dozzle、Beszel 和 TEST 的独立访问入口。仅允许本人设备，保留各自鉴权，按服务隔离 Cookie。TEST 外层核对精确 HTTPS 来源及用户身份，内层使用 localhost:18080，保留 CSRF，不能把任意来源转换为可信来源。测试标识和原来的隧道应保留。Mac 原转发 19000 的 /dozzle/ 跳转到登录页，18090 返回 Beszel 首页。上述结果仅证明本地转发可用。

[Mac 组网核验](../M0-F07-MAC.md)记录共同的证书前置。Windows 端单独验证入口、访问限制和回退。真实跨设备登录、日志流、监控更新、TEST 会话及错误来源拒绝均需在对应私网入口验收。
