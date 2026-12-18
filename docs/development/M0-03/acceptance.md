# M0-03 验收映射

| ID | 状态 | 证据 |
|---|---|---|
| DEP-02 | PASS | 空卷 Compose、migrate/recover、六服务 health、Web→API health；migrate/recover 分别失败时下游阻断 |
| DEP-03 | PASS | UID/GID 10001、只读根、cap-drop、tmpfs、loopback port、secret/卷权限；stop/start 与强制容器重建后数据保留 |
| SEC-01 | PASS | 仅 Web loopback；非法 Host 421；DB/API 不发布；forwarding headers 拒绝 |
| SEC-02 | PASS | Session digest、CSRF、Origin、Host、Argon2id、限速、过期、轮换、注销 |
| SEC-09 | PASS（scope） | Secret 不输出、异常脱敏、本地泄漏检查通过、完整镜像扫描通过；CI secret scan 配置保留但远端未运行 |

## 未覆盖

- linux/amd64
- 真实平台、AI、金融工具、付费调用
- 完整业务 REST、Task/Worker/Recovery

## 2026-12-19 本机 API 凭据挂载恢复

关联 DEP-02、DEP-03、SEC-02、SEC-09 和 M1-02。沿用 ADR-035、原镜像、原版探针与原授权模式。

- 00:19 观察到 Docker 健康检查连续失败 179 次，首个错误为 `/run/secrets/db_app` 缺失。原宿主机临时目录仅余 db_collector，API 的 4 个源文件全缺。运行中的 API 能用已加载配置响应 HTTP，新探针进程需要从源文件重新加载。文件消失的具体执行者未确认。
- 从本实例应用的私有内存盘恢复 6 个原有应用凭据，在本机 `secrets/finintel-demo` 保存，目录 0700、文件 0400，Git 与构建上下文均排除。跨服务核对 db_app、provider_key 和原 db_collector 一致，未重置密码或重新生成密钥。只给仍使用原目录的后台服务补齐缺失的 db_app、provider_key、platform_key 源文件。补文件不保证已失效的旧绑定会重新指向新文件。
- `cd backend && .venv/bin/python -B -m pytest -q tests/test_secrets.py tests/test_config.py tests/test_session_api.py` 退出 0，31 项通过。Compose 展开后比对 API 镜像 ID、命令、源码、卷、环境、健康探针与原实例一致。用下述配置运行一次性 API 探针，数据库、表数、版本 m101_0004 和恢复标记通过。切换前用独立观察程序的只读采样确认 1 路监控、0 超时、0 录制、0 租约。

以下是本次本机部署命令。配置引用当前工作区的本地发布文件，仅适用于该实例的 API。后续发布需使用对应的已验源码，并保留持久凭据引用。

```sh
export FININTEL_SECRET_DIR="$PWD/secrets/finintel-demo"
export FININTEL_DATA_DIR=/private/tmp/finintel-experience/data
api_compose() {
  docker compose -p finintel-demo --env-file .env.example \
    -f compose.yaml -f deploy/auth.compose.yaml -f deploy/auth-local.compose.yaml \
    -f deploy/lan.compose.yaml -f data/releases/verified082-0wvfya54/api.yaml \
    -f data/releases/api-mount-Rk2Hlh/api.yaml "$@"
}
api_compose run --rm --no-deps --pull never -T api python -B -m finintel.healthcheck --role api
api_compose up -d --force-recreate --no-deps --no-build --pull never --wait --wait-timeout 65 api
```

- 两条最终命令均退出 0。首次试跑的 run 不支持 --no-build，去掉后通过。普通 up 沿用旧容器仍不健康，显式仅重建 API 后 4 个挂载均只读，连续探针通过。通过网关分别访问本机和指定私网地址的 `/api/v1/health` 与 `/api/v1/session`，均为 200，数据库可用，匿名会话仍要求密码。
- 采集器、授权网关、数据库、Worker、Scheduler 和 Web 的容器 ID 未变。Collector 授权探针 ready，自动录制启用、付费关闭。00:23:53 和 00:24:53 两次观察均 1 路、无超时或重复录制。未发起新直播。原媒体未移动，在 `data/recovery/secret-mount-3QY5Tz/media` 留存本机保护副本。切换前后均按 SHA-256 比对 2366 个文件，含 188 个 MKV、1796 个 TS。保护副本沿用媒体留存规则。
- 无迁移。回退 API 版本时保留持久挂载并重新执行相同就绪检查。当前媒体工作目录及其他容器仍使用原临时路径，管理凭据 db_admin、db_owner、db_backup 未在应用副本内，未轮换数据库角色。整套重启前需先恢复这些凭据，复核其他服务的持久挂载和媒体目录，避免在监控或录制期间整体重建。
- 生产 TLS/远程访问

## M0-04 集成关闭项

- SSE 建立后的 Session logout、撤销与自然过期主动断流已通过。
- Task/Worker/Recovery 的 Fake 全链路已通过。
