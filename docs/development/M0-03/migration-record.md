# M0-03 Session 数据库迁移记录

- Alembic revision：`m003_0001`
- Parent：`m002_0008`
- 新增：`finintel.local_sessions`、`finintel.login_throttle`
- 最终业务表：82
- `finintel` 表总数（含 Alembic 版本表）：83
- Procrastinate 表：4，独立 schema

## local_sessions

保存 Session HMAC 摘要、CSRF SHA-256 摘要、认证状态、闲置/绝对过期、撤销和轮换指针。
唯一 `token_hash`；`idle_expires_at <= absolute_expires_at`；`replaced_by_id` 自引用 FK。

## login_throttle

单例 `scope='local'`，持久失败窗口、failure count 和 blocked until。连续失败阈值/窗口/限速
由配置控制。

## 权限

迁移后 `post_queue_grants` 为新表授予 app DML 和 backup SELECT；app 对 credentials 的
列级限制保持不变。迁移记录由 M0-03 真实空库及 Compose 重复 migrate 验证。

## 回滚

`m003_0001` 为 forward-only。生产回滚使用升级前一致备份或隔离恢复，不自动 drop 表。
