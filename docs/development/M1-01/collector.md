# M1-01 · Collector 平台凭证通道

2026-12-17 用户批准 ADR-021 的专用登录角色方案。本次覆盖 FR-01、CAP-01、AT-018 的存储前置条件。未验收完整登录态复用、UI-035 或真实平台行为。

> 本页记录 m101_0001 的历史验证。当前版本与后续回滚限制见[会话及绑定验证](session-binding.md)。

## 部署和回滚

- 使用与原部署一致的 secret 目录。现有初始化工具增加独立随机文件 `db_collector`，保留已有文件。升级前核对原有密钥和备份，避免在错误目录生成替代密钥。数据库引导需读取此口令，应用侧仅 Collector 挂载该文件及平台密钥。普通连接用于业务配置。
- 空库由 `deploy/db/10-bootstrap.sh` 创建角色。旧卷需要先更新数据库容器的脚本和 secret 挂载，在维护窗口由数据库管理员在 db 容器中运行 `bash /docker-entrypoint-initdb.d/10-bootstrap.sh --collector-only`。仅用于角色尚不存在的情况，重复创建会失败，不轮换已有口令。
- 再使用项目的 migrate 入口升级到 `m101_0001`，执行队列授权与权限检查。专用角色缺失或角色属性不符会使升级失败。未修改业务表、密文格式或 API。
- 回滚需停止新版本应用写入，用本次迁移版本执行 `alembic downgrade m003_0001` 并配套旧版应用及授权脚本。回滚撤销专用角色的表和 schema 权限，恢复旧版 app 的插入与部分元数据更新权限，仍禁止读取密文。角色与 CONNECT 保留，可由管理员停用。密文和密钥均须保留。

## 验证记录

以下命令退出码均为 0。首条在仓库根目录执行，其余在 backend 下执行。

| 命令 | 实测结果 |
|---|---|
| `bash scripts/test_m101_db.sh` | 独立 PG17 临时容器、空库升级、Alembic check、82 张业务表、权限降级、缺角色拒绝、旧库补建角色、再升级、原测试密文保留、重复部署授权。2 个集成测试通过。额外授予 tasks 读取权限后 verify 拒绝，撤回后通过 |
| `.venv/bin/pytest -q -m 'not integration'` | 75 通过，35 未选，含 Compose 挂载声明与配置角色检查。1 条 Starlette/httpx 弃用警告 |
| `.venv/bin/ruff check src tests/test_config.py tests/integration/test_collector_credentials.py alembic/versions/m101*` | 通过 |
| `.venv/bin/mypy src tests/test_config.py tests/integration/test_collector_credentials.py` | 90 个文件通过 |

集成测试使用合成口令、密钥与登录态。验证普通角色不可读取或写入密文，专用角色不可读取任务、队列和本地会话，备份角色只读。通过 Collector 运行上下文验证并发首次插入和更新各只有一个成功，错误安装标识无法解密，过时撤销与撤销后的迟到更新失败。

未运行完整 Compose 服务、备份恢复、真实平台或供应商调用。下一步接入稳定的安装标识、官方状态复验、短时 Lease 与 AuthSession 单飞。调用者必须先完成复验，存储层不会自行联系平台。首次授权结果仍需由 AuthSession 校验取消和过期，防止失效二维码在无活动记录时写入。
