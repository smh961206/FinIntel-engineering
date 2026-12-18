# M0-03 本机持久化与恢复验收

2026-12-19，上海时间。适用本机 finintel-demo，覆盖 M0-02 的角色复核、M0-03 的 DEP-02、DEP-03、SEC-09 和 M1-02 的录制保护。沿用 ADR-035 与 ADR-074 的访问及自动录制配置。未改变角色权限、密码策略、数据库结构或录制策略。

## 日常发布

本机私有目录为 `secrets/finintel-demo` 和 `data/finintel-demo`。应用凭据、数据库管理凭据共 9 个，目录 0700、文件 0400。工作目录包含 media、exports、backups、models。它们和部署快照都在版本控制与镜像上下文之外。数据库继续使用原 `finintel-demo_pgdata` 命名卷。不要从旧命令复制临时目录环境变量。

在仓库根目录运行以下检查。release 指向本机部署快照，后续增量发布将经验证的新源码覆盖文件追加在 stack.yaml 后。切换前后均须使用同一组配置。示例只检查，不重启服务。

```bash
set -eo pipefail
release="$PWD/data/releases/persistence-jVum5h"
persisted_compose() {
  docker compose -p finintel-demo --env-file .env.example --env-file "$release/persist.env" \
    -f compose.yaml -f deploy/auth.compose.yaml -f deploy/auth-local.compose.yaml \
    -f deploy/lan.compose.yaml -f deploy/auto-record.compose.yaml \
    -f "$release/stack.yaml" "$@"
}
persisted_compose config --format json | python3 scripts/check_local_mounts.py
persisted_compose config --format json | python3 scripts/check_local_mounts.py --running
```

第一条检查凭据存在性、权限、角色分配、挂载路径、数据目录读写模式和原卷名。第二条比对运行容器，直接检查容器能否读取源文件，不回显内容。缺少文件、路径漂移或旧绑定失效均阻止继续。挂载检查不能证明密码正确或服务健康。发布前另查原集群标识、镜像、授权、直播状态、录制运行、有效租约与轮询进度。

## 备份与恢复演练

- 原目录保留，复制历史备份和工作目录至持久路径，以 SHA-256 核对 2380 个文件。188 个 MKV 中有 3 个历史空文件，未登记为可用录像，全部保留。用数据库中 ready 媒体的路径、大小和 SHA-256 独立核对 183 项。
- 先执行 `pg_dump -U postgres -d finintel -Fc --lock-wait-timeout=5s`，输出限制在本机私有恢复目录 `data/recovery/db-persistent-1219`。用 `pg_restore -l` 与 `pg_restore --file=/dev/null` 校验。未将密钥文件打入备份。
- 同一镜像新建无网络、无端口、仅内存盘的空 PG17，创建对应角色后仅向空库执行 `pg_restore --exit-on-error --single-transaction`，核对版本 m101_0004、11 场直播、24 次运行与 3 份平台授权。全程不启动平台或付费任务。未恢复到正式库，未演练跨机器和整机灾难恢复。
- 在隔离库以随机测试数据演练 psql 的密码交互及 TCP 认证。确认无管理客户端后，对正式库仅轮换 postgres、finintel_owner、finintel_backup，原生密码交互使用 SCRAM 和单事务，未把密码放进参数、环境变量或日志。切换前与切换后均逐一独立认证成功。应用和采集器账号、平台及会话密钥保持原值。
- `persisted_compose run --rm --no-deps --pull never -T api python -B -m finintel.healthcheck --role api` 通过。其他应用用同样隔离方式加载各自 RuntimeContext、验证数据库及目录权限，未运行第二个自动采集器。首次检查假设所有 MKV 非空而失败，随后比对原始目录和已登记媒体，确认历史空文件未登记。

## 切换、复核与回退

- 先核对服务镜像 ID、容器 ID、原数据库卷和 PG_VERSION、集群标识、媒体内容与环境差异。确认监控离线并且无未结束场次、扫码、在录任务或有效租约。紧随成功轮询切换，若状态未知、录像变化或并行部署改变容器 ID 就停止并复核。
- 使用 `persisted_compose up -d --force-recreate --no-deps --no-build --pull never` 分次指定 db、collector、worker 与 scheduler、api。00:50:01～00:50:04 数据库重连，集群标识未变。数据库重连期间 Worker 和 Scheduler 自动重启，随后按计划迁移。00:50:36 采集器开始切换，00:51:00 健康。未额外发起平台请求，未改变监控账号、停止策略或自动录制开关。Worker、Scheduler 固定到 1ff0d94 源码，API、授权网关继续使用原快照。
- 另一批抖音发布曾把采集器媒体目录指回临时路径，运行检查捕获差异。两目录完全一致，保留并行发布版本 douyin085-dDrWCj。状态未知时本轮未重建；再次尝试时发现并行操作已正确切换，未重复覆盖。最终 7 个业务容器健康，4 类工作目录、凭据挂载与原数据库卷均通过检查。原版 API 及授权通道探针 ready，自动录制开启，付费关闭。本机与局域网 health、session 均 200，匿名访问要求密码。再次逐项核对 183 个已登记媒体，全部匹配。
- 旧观察任务累计 97 个样本，异常 0，记录保留在本机发布目录 old-samples.jsonl。新任务 finintel-m102-observe-persistent 沿用原镜像和源码、只读挂载持久媒体目录及 db_app。开始时间为 00:51:37，与旧任务重叠采样后停旧任务。新 72 小时窗口单独统计。00:54:37 有 1 个监控超时样本，抖音状态 UNKNOWN、原因 ERROR，未确定根因。00:55:08 和 00:55:39 再次确认 OFFLINE，未发现新场次或未释放租约。该异常保留，新窗口尚不能判通过。
- 运行 `backend/.venv/bin/python -B -m pytest -q scripts/test_local_mounts.py` 10 项，backend 目录运行 `.venv/bin/python -B -m pytest -q tests/test_secrets.py tests/test_config.py tests/test_session_api.py tests/test_recording_acceptance.py` 45 项，均退出 0。新增脚本 Ruff 检查、格式检查、mypy --strict 通过。首次 lint 的 unittest 断言已改为 pytest 精确匹配。
- 回退时以最新挂载为准，只换失败服务的已验镜像或源码。保留新管理密码、原 PG 卷和持久媒体，禁止将旧目录覆盖到新录制上。原始临时目录只用于对照，不再用作启动源。未做整机重启、异机恢复或新直播端到端验收。
