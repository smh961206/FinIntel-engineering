# 配置管理 V1.0

[部署配置加载](../../backend/src/finintel/config/loader.py)与[正式服务运行配置](../../backend/src/finintel/ai/service_runtime.py)分开管理。部署决定模式、可访问范围与密钥挂载。正式服务由管理中心发布，任务保存当时实际使用的配置、价格和模型快照。

## 启动配置

Pydantic Settings 叠加版本化 YAML、DB 白名单配置和部署环境，最终执行不可覆盖的安全校验：

```text
安全不变量 > FININTEL_* 环境部署值 > DB settings(config.*) > config/defaults.yaml
```

- YAML、环境字段和队列契约均 `extra=forbid`；非法值不进入运行时。
- DB 仅允许 `config.budget.currency`、`config.budget.daily_limit`、
  `config.budget.monthly_limit`、`config.media.retention_days`、
  `config.media.asr_temp_hours`。其他 `config.*` 键自动阻塞。
- 基础 Compose 使用 `fake`，真实采集和付费开关均关闭。授权通道另由[部署叠加配置](deployment.md)控制。密钥存在不会自动开启真实能力。
- `bili_trial` 与 `auto_record` 仅允许 Collector 显式开启采集，前者需指定单场，后者拒绝混入单场变量。两者均关闭付费。
- `live_asr` 仅允许 Worker 显式开启付费，范围须为指定场次、下一场或长期账号模式。指定场次与下一场试用要求正数日、月人民币预算。长期账号模式遵循 [ADR-179](../adr/ADR-179.md)，常规调用不设置本地金额上限，保留授权、服务停用、费用估算、预留、结算和未知费用对账。开发测试仍需独立授权和预算。
- 日/月预算默认均精确为 `Decimal("0")`；负值、非法币种、月预算小于日预算均拒绝。
- 队列并发必须为 1～32；配置校验失败不会发布 setup 成功或启动业务服务。
- 默认模式下 `public_origin` 必须为 loopback HTTP(S) 且存在于精确 Origin allowlist；Host 仅允许
  `localhost`、`127.0.0.1`、`::1`。公网远程模式拒绝启动。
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

对已登记任务，配置、提示词、输入和计费版本按场景冻结。发布后复核实际加载情况，避免用最新设置解释历史任务。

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

## 正式外部服务配置与准入

- [管理中心](../../backend/src/finintel/ai/service_admin.py)维护目录、可用范围、服务停用、场景路由与版本。业务策略 `external_services.policy` 独立于 `config.*`，发布校验基线、幂等和审计。ADR-157 的全局暂停与金额限制字段按 ADR-179 保留历史兼容。
- [Worker](../../backend/src/finintel/entrypoints/worker.py)在受控模式启动时经 `load_managed_providers` 读取管理中心配置，登记实际加载版本。按 [ADR-160](../adr/ADR-160.md) 区分已发布与已加载。旧试用文件兼容仅用于既有迁移路径，不能据此绕过管理中心。
- 按 [ADR-163](../adr/ADR-163.md)，DeepSeek 服务共用加密托管凭据，服务参数、价格与准入分别管理。密钥只写入，界面核对配置状态与版本。禁止把明文写入 YAML、.env、日志、测试快照和普通回执。
- [准入与费用](../../backend/src/finintel/ai/budget.py)按实际模式核查授权、请求键与适用额度。多币种需保留原币、转换来源和时点。等待预算保护输入媒体，结果或费用未知先对账。
