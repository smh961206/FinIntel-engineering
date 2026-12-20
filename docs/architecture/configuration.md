# 配置管理 V1.0

默认配置 `config/defaults.yaml`，原 `config/ai`、`config/runtime`、`config/workflows` 保持版本化契约。Pydantic Settings 在启动时严格校验；未知字段、负预算、无界并发、无有效供应商能力/价格均拒绝执行相关付费任务。优先级：不可覆盖安全不变量 > 显式启动参数/环境部署变量 > DB 已发布可编辑业务配置 > 按版本 YAML 默认。secret file 是独立命名空间，禁止 UI 覆盖部署安全。运行任务冻结有效配置、prompt、schema、model、price/version hash；动态配置仅影响新任务，预算/取消/权限撤销等 gate 在每次外部调用前重新检查。DB 设置变更生成审计及事件，不能直接执行任意代码。

| 配置组 | 来源 | 可热更新 |
|---|---|---|
| 监听地址、DB、卷、密钥路径、运行模式 | env/secret files | 否 |
| 平台监听、博主、保留策略 | DB、YAML | 新任务，依赖保护不变 |
| 模型、Provider quota、工具权限 | DB 版本化、配置文件 | 新任务；撤权即时 |
| 预算日/月、价格快照 | DB + provider 记录 | 准入即时，历史不改 |
| 报告调度、时区 | DB | 生成新 occurrence，旧周期保留 |
| 队列/心跳/磁盘阈值 | config/runtime + 管理设置白名单 | 需 drain 或重启 |
| UI偏好 | 前端局部持久 + DB必要配置 | 是 |

初始预算日/月=0，付费请求禁用；只有用户明确设置预算、有效价格/配额并启用真实模式才允许提交。多币种账本原币与预算币分离，汇率带来源/时点；无有效换算不允许新付费请求。禁止把 API key 明文写入 .env 或 YAML；`*_FILE` 为仅路径引用，读取后不打印；缺少必需文件应 fail closed。Fake mode 不调用网络，`capture_enabled=false` 默认，不以可用 API key 自动切换。价格、请求时限、模型版本均待供应商 POC。

## M0-03 正式实现

Pydantic Settings 叠加版本化 YAML、DB 白名单配置和部署环境，最终执行不可覆盖的安全校验：

```text
安全不变量 > FININTEL_* 环境部署值 > DB settings(config.*) > config/defaults.yaml
```

- YAML、环境字段和队列契约均 `extra=forbid`；非法值不进入运行时。
- DB 仅允许 `config.budget.currency`、`config.budget.daily_limit`、
  `config.budget.monthly_limit`、`config.media.retention_days`、
  `config.media.asr_temp_hours`。其他 `config.*` 键自动阻塞。
- M0-03 仅接受 `mode=fake`，`capture_enabled=false`、`paid_calls_enabled=false`、
  `remote_enabled=false`。API Key 是否存在不改变模式。
- ADR-151 提出 M1-03 的 Worker 专用 `live_asr` 受控模式。仅显式开启付费调用、指定场次、独立 secret file、价格快照和正数日/月人民币预算后允许启动。默认模式和其他服务配置沿用现状，真实启用待审核。
- 日/月预算默认均精确为 `Decimal("0")`；负值、非法币种、月预算小于日预算均拒绝。
- 队列并发必须为 1～32；配置校验失败不会发布 setup 成功或启动业务服务。
- `public_origin` 必须为 loopback HTTP(S) 且存在于精确 Origin allowlist；Host 仅允许
  `localhost`、`127.0.0.1`、`::1`。远程模式在完整 TLS、密码、可信代理和审计未实现前拒绝。
- ADR-035 显式私有局域网模式默认关闭。`lan_enabled=true` 时仅允许显式 RFC1918 IPv4、
  强制 `password_required=true`，并校验 `public_origin`、`allowed_origins` 与
  `allowed_hosts`。常规局域网模式要求 HTTPS 和 Secure Cookie。
- 2026-12-18 批准可信私网 HTTP 例外：同时启用 `lan_enabled=true`、`lan_http_enabled=true`、
  `password_required=true`，`bind` 必须是唯一指定 RFC1918 IPv4，私网 Origin 必须精确匹配；
  拒绝通配绑定、额外私网来源及公网 `remote_enabled=true`。

### 热更新边界

| 配置 | 生效范围 |
|---|---|
| DB 预算、媒体保留、词库/博主/平台策略 | 新准入或新任务；预算/撤权 gate 每次外部调用前重查 |
| Queue 并发、心跳、Session 时长、Host/Origin、密钥文件 | 本版本需重启 |
| DB、端口、卷、运行模式、远程开关 | 不可热更新 |
| Prompt、Schema、模型与价格 | 冻结到任务；仅影响新任务 |
| Secret keyring active `key_id` | 新密文使用新 key；旧 key 保留只读至重加密完成 |

`finintel.config.snapshot` 提供冻结 Task 配置快照和 canonical SHA-256 接口，只供后续 Task
`input_manifest` 使用；M0-03 不创建或执行 AI 任务。

### Secret files

- 平台、供应商、Session 使用三个独立版本化 keyring；每个 key 为 32 字节，内容不输出。
- 主机初始化后目录 0700、文件 0400。Docker Compose 非 Swarm 会忽略 secret
  `uid/gid/mode`，因此应用把只读 `/run/secrets/*` 复制为 UID 10001 的
  `/tmp/finintel-secrets/*` 0400 文件，再执行严格读取。源文件不得有写位。
- AES-GCM envelope 包含 format version、key_id、12-byte nonce 和 ciphertext；AAD 绑定
  installation、record、purpose、key_id 和 format version。未知 key、篡改或错误 AAD
  一律认证失败且不返回明文。
- Collector 仅获得 platform keyring；Worker 仅获得 provider keyring；API 仅获得 Session
  与 provider keyring；Scheduler 无业务密钥。普通 app DB 角色仍不能读取凭证 ciphertext。

## ADR-157 外部服务准入策略

`external_services.policy` 与其 `external_services.policy.version.<revision>` 历史是独立业务配置，不进入 deployment `config.*` 白名单。发布校验基准 revision、幂等和审计。真实适配器每次新费用预留读取最新策略；暂停、服务限制、博主/场次限制、日/月附加额度与现有部署授权共同生效。附加额度只收紧现有额度，原有费用预留与结算保持。新准入同事务保留策略版本；服务器密钥、接口地址和真实运行模式仍受部署及供应商审批控制。
