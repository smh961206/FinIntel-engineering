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
