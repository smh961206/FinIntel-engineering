# M0-03 配置优先级与热更新

## 生效顺序

1. 代码安全不变量（不可覆盖）
2. `FININTEL_*` 显式环境部署值
3. DB `settings` 中白名单 `config.*`
4. `config/defaults.yaml`

实现先读取 YAML，再应用 DB 白名单，再应用环境值，最后由 Pydantic 重新验证并执行安全不变量。

## Fail-closed 用例

| 用例 | 结果 |
|---|---|
| YAML 未知字段 | 拒绝 |
| 环境 unknown FININTEL key（测试注入路径） | 拒绝 |
| 未知/安全 `config.*` DB key | 拒绝 |
| 负预算 | 拒绝 |
| 非法队列并发 0 | 拒绝 |
| `capture_enabled=true` | 拒绝 |
| `paid_calls_enabled=true` | 拒绝 |
| `remote_enabled=true` | 拒绝 |
| 非 Fake mode | 拒绝 |
| Host wildcard | 拒绝 |
| 缺失 DB password path | 拒绝 |
| 缺失/错误权限业务 keyring | 启动失败 |

## DB 白名单

- `config.budget.currency`
- `config.budget.daily_limit`
- `config.budget.monthly_limit`
- `config.media.retention_days`
- `config.media.asr_temp_hours`

这些业务值可影响新请求；预算/撤权 gate 仍须在每次外部调用前重查。Queue、Session 时长、
Host/Origin 和密钥路径需重启，运行模式/DB/卷/远程开关不可热更新。
