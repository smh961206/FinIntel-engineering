# M0-03 配置、安全会话及 Compose Fake 部署实施报告

- 任务：M0-03
- 日期：2026-12-13
- 请求基线：M0-02 `4b56806`
- 实际父提交：`a6ab275`（并行 POC-03 Stage B1 独立提交）
- 关联：ARCH-07、14、29、63～65、67、69、71～78、80、83、84
- 验收：DEP-02、DEP-03、SEC-01、SEC-02、SEC-09
- 执行范围：本地 linux/arm64 Docker Compose、一次性 PG17、合成密码和 Fake 服务；无真实平台、AI、金融工具或付费调用

## 1. 结论

M0-03 在 linux/arm64 Fake 范围完成，任务状态为 `passed`。实际启动 web、api、collector、worker、scheduler、db
六类常驻服务和 migrate、recover 一次性任务；空卷迁移、Session/CSRF、密码登录、过期、
注销、Host/Origin/代理头拒绝、Secret 失败、普通 stop 持久化、数据库容器强制重建后的
数据持久化，以及 migrate/recover 分别失败时阻断下游均通过。

该结论范围仅为 M0-03 Fake/基础设施。AMD64、SSE 断线集成、真实业务 API、
真实采集和付费调用仍未验证。

## 2. 配置管理

实现位于 `backend/src/finintel/config/`。优先级：

```text
不可覆盖安全不变量 > FININTEL_* 环境值 > DB settings(config.*) > defaults.yaml
```

严格校验覆盖 YAML/环境未知字段、负预算、非法队列并发、错误 Session 时长、非 loopback
Host/Origin、远程模式和非 Fake 开关。默认 `daily_limit=0`、`monthly_limit=0`、
`capture_enabled=false`、`paid_calls_enabled=false`、`remote_enabled=false`。API Key
存在不会触发真实模式。

DB 只允许预算和媒体保留白名单键；未知 `config.*` 键 fail closed。热更新、重启、不可变
配置及任务快照边界见 [configuration-precedence.md](configuration-precedence.md)。

## 3. Secret Files 与加密

平台、供应商、Session 各自使用独立版本化 keyring。主机初始化目录 0700、文件 0400。
Docker Compose 非 Swarm 忽略 secret `uid/gid/mode`；实际启动中源文件仅只读且无写位，
应用再复制到 `/tmp/finintel-secrets/*`，运行时副本验证为 `10001:10001:0400`。

AES-256-GCM envelope 使用 12-byte 随机 nonce、format version、key_id 和上下文 AAD。
单元测试验证 round-trip、nonce 不同、轮换读取、篡改、错误 key 和错误 AAD 均安全拒绝。

服务密钥边界：

| 服务 | Session key | Provider key | Platform key |
|---|---:|---:|---:|
| API | 是 | 是 | 否 |
| Collector | 否 | 否 | 是 |
| Worker | 否 | 是 | 否 |
| Scheduler | 否 | 否 | 否 |
| migrate/recover | 否 | 否 | 否 |

DB app 角色仍不能读取 `platform_credentials.ciphertext`。平台/供应商专用 DB 角色继续留待真实
接入和 M5-02。

## 4. Session 与 CSRF

新增正式 Alembic `m003_0001`：

- `finintel.local_sessions`：token HMAC 摘要、CSRF SHA-256 摘要、认证/密码认证标志、
  闲置/绝对过期、撤销和轮换指针；
- `finintel.login_throttle`：持久失败窗口、失败次数和限速截止。

实现 API：

| 方法 | 路径 | 行为 |
|---|---|---|
| GET | `/api/v1/health` | 基础健康、DB、Schema、表数、Fake 开关、真实业务未实现 |
| GET | `/api/v1/session` | local no-password 自动认证；password mode 创建 pre-auth session |
| POST | `/api/v1/session/login` | Argon2id、CSRF、Origin、限速、成功后 Session 轮换 |
| POST | `/api/v1/session/logout` | Idempotency-Key、CSRF、Origin、撤销并删除 Cookie |

Cookie 为 HttpOnly、SameSite=Strict；默认 HTTP local 模式不设置 Secure，HTTPS 配置时设置。
Session token 使用高熵随机值与 active Session key HMAC，不在数据库保存原 token/CSRF。
密码连续 5 次失败后持久限速；成功登录重置失败窗口。

所有写请求执行精确 Origin allowlist。API 拒绝 `Forwarded`、`X-Forwarded-*` 和
`X-Real-IP`，不据其判断本地信任。Web 使用独立 default server，对非法 Host 返回 421。

## 5. Compose Fake 部署

`compose.yaml` 实际启动拓扑：

```text
db healthy
  -> migrate
  -> recover
  -> api + collector + worker + scheduler
  -> web
```

- 六常驻 + migrate/recover 两一次性任务均实际运行；migrate/recover exit 0。
- 仅 Web 发布 `127.0.0.1:8080`（自动测试使用隔离端口 18080）。DB/API 没有 host port。
- database/frontend 网络 internal；Web 另有最小 `edge` 网络用于 loopback 端口发布。
- 应用 UID/GID 10001、只读根、cap-drop ALL、no-new-privileges、tmpfs。
- Collector 保留 Playwright Chromium Sandbox/FFmpeg；Fake 模式不调用真实平台。
- API、Collector、Worker、Scheduler 健康检查分别验证 DB/Schema、heartbeat 和 Fake 开关。
- 普通 `docker compose stop` 不删除命名 PG 卷；重启后持久 `settings` 标记仍存在。
- Procrastinate 四表完整时 migrate 幂等跳过；部分 schema 则阻塞。

## 6. 实际故障与修正

实际启动中发现并修正：

| 问题 | 分类 | 处置 |
|---|---|---|
| backend 缺少 `greenlet` | 运行时依赖 | 显式锁定 `greenlet 3.5.6` |
| DB bootstrap 无执行位 | 文件模式 | 脚本设为可执行 |
| `finintel.secrets` 被 `.dockerignore` 排除 | 打包 | 包重命名 `finintel.secret_store` |
| Compose 非 Swarm 忽略 secret UID/mode | 平台限制 | 只读源 + app UID 0400 私有副本 |
| internal-only Web 不建立 host port | 网络结构 | Web 增加最小 `edge` 网络 |
| Procrastinate 重复 apply 非幂等 | 迁移 | 四表完整跳过，部分安装阻塞 |
| Session 自引用 FK 写入顺序 | ORM事务 | 新 Session 先 flush，再撤销旧 Session |

这些失败均保留在最终命令记录和修正后证据中，不用放宽安全检查掩盖。

## 7. 验收映射

| 验收 | 结果 | 证据 |
|---|---|---|
| DEP-02 | PASS | 空卷 Compose 启动、8 服务、Web→API health；migrate 与 recover 分别失败时下游不启动 |
| DEP-03 | PASS | 非root、只读根、cap-drop、loopback port、Secret/卷权限；普通 stop 与强制容器重建后数据均保留 |
| SEC-01 | PASS | 仅 Web loopback；非法 Host 421；internal DB/API |
| SEC-02 | PASS | Session/CSRF/Origin/Cookie/Argon2id/限速/过期/注销/代理头拒绝 |
| SEC-09 | PASS（scope） | Secret 不输出；异常脱敏；本地泄漏检查通过；Trivy secret scan/CI 配置已保留但远端未运行 |

完整原始启动输出见 [compose-gate.txt](evidence/compose-gate.txt)，机器摘要见
[compose-summary.json](evidence/compose-summary.json)，完整发布命令输出见
[release-check.txt](evidence/release-check.txt)。

最终 linux/arm64 镜像与扫描：

| 镜像 | 实际镜像 ID | 大小（bytes） | Critical | High | Medium | Low |
|---|---|---:|---:|---:|---:|---:|
| backend | `sha256:be120765…dec` | 394104154 | 0 | 0 | 56 | 5 |
| collector | `sha256:4b024a99…f1a` | 3952147113 | 0 | 0 | 221 | 15 |
| web | `sha256:e70ba8c5…5f5f` | 23925944 | 0 | 0 | 0 | 0 |
| maintenance | `sha256:e7d69946…a148` | 283719754 | 0 | 0 | 21 | 3 |

完整 digest、基础镜像多架构 manifest/子 digest 和未验证范围见
[environment.yaml](environment.yaml) 与
[images.yaml](../supply-chain/images.yaml)。

## 8. 验证命令

| 命令 | 结果 |
|---|---|
| `make check` | PASS；Python 67 passed、33 个真实 PG 用例按环境跳过，web 11 passed；4 组离线契约通过 |
| `make test-db` | PASS；`m003_0001`、82 表、角色与 13 项真实 PG17 不变量通过 |
| `make test-compose` | PASS；六常驻 + migrate/recover、Session、任务、SSE、恢复、强制重建持久化及两类失败阻断通过 |
| `make supply-chain` | PASS；pip-audit 0 已知漏洞，许可证和 SBOM 通过 |
| `make images` / `make smoke-images` | PASS；四个 arm64 镜像构建、Smoke 和 Chromium Sandbox 通过 |
| `make smoke-media` | PASS；Chromium、H264/AAC→PCM、MP4 seek 通过 |
| `make scan-images` | PASS；四个 arm64 镜像的完整未过滤 SARIF 与 manifest 已生成 |
| `make security-gate` | PASS；四镜像 0 Critical/0 High，例外与 VEX 使用数均为 0 |
| `make image-sbom` | PASS；四个最终镜像 CycloneDX SBOM 已生成 |
| `make release-check` | M0-03 基线通过；最终集成按 check/test-db/test-compose/supply-chain/images/scan/gate 分项重跑 |

四组离线契约均包含在 `make check`。AMD64 未实际运行。

2026-12-14 最终合并态重跑时，镜像构建由 `make test-compose` 完成，并重新执行了
`make supply-chain`、`make image-sbom`、`make scan-images` 与 `make security-gate`；
上表和对应报告均为该合并态结果。

## 9. M0-04 最终集成状态

后续 M0-04 集成已完成：正式 FastAPI 入口挂载 Task/Attempt/Snapshot/SSE Router，
Session/CSRF/Host/Origin 继续使用本任务实现；Worker、Scheduler、Recovery 已替换 Fake
占位并保持 heartbeat healthcheck。Session logout、撤销与自然过期会终止已建立的 SSE
连接。真实 Nginx 已验证 SSE 不缓冲、Last-Event-ID 重放、cursor prune 与 epoch reset。

集成报告见 `docs/development/M0-04-integration/report.md`。本任务仍不包含 M1/M2 真实
平台采集、AI、金融数据或付费调用。

## 10. 回滚

代码回滚为撤销 M0-03 提交；数据库 `m003_0001` 为 forward-only，回滚使用升级前一致备份或
隔离恢复，不自动执行破坏性 downgrade。普通停止不删除数据卷。
