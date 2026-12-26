# 契约批准状态与版本解释

ARCH-01～84 已获批准。工程设计 V1.0、接口版本、数据库迁移版本、部署状态和验收结论分别记录。POC 门槛见[验证矩阵](poc-matrix.md)，任务证据见[进度](progress.yaml)。

## 如何核对实现

| 范围 | 当前依据 |
|---|---|
| API 与 Web | [OpenAPI](../../openapi.yaml)含规划投影。按[路由入口](../architecture/api-endpoints.md)、DTO、[生成类型](../../apps/web/src/api/schema.ts)、[实际页面](../design/web-current.md)及 HTTP 测试核实。契约中登记的接口可能尚无页面，例如[直播单阶段重算](M1-08.md) |
| 数据库 | [参考 DDL](../architecture/database/runtime-extension-status.md)保留 M0-02 的 80 张业务表基线。[会话迁移](../../backend/alembic/versions/m003_0001_local_sessions.py)和[站内通知迁移](../../backend/alembic/versions/m109_0001_notices.py)各增加两张。运行要求查 [app_runtime.py](../../backend/src/finintel/app_runtime.py)，实例版本另核对。Procrastinate 框架表单独管理 |
| 任务和服务 | M0-04 的 Task、Attempt、Worker、恢复和 SSE 已集成。按[任务运行时](../architecture/task-runtime.md)核对实际处理器，按[配置管理](../architecture/configuration.md)区分已发布、进程加载及任务冻结版本。常规直播、受控试用和历史 A/B 分别核验授权与费用 |
| 正式变更 | 先评审契约、样本和兼容性，更新路由、DTO、生成类型与测试。数据库只用 [Alembic 增量](../../backend/alembic/versions/)。M0-05 的 OpenAPI 3.1.1 与生成类型校验仅证明当时版本，新增接口需重跑适用检查 |

## 平台授权与直播

- 复用有效加密登录态。扫码单飞、失效和房间归属见 [M1-01 验收](M1-01/acceptance-20261218.md)。按[房间绑定规格](../architecture/live-room-binding-v2.md)优先自动解析，未命中允许手填核验，成功后锁定。B 站不支持短号。监控与录制按[平台账号独立](../adr/ADR-162.md)。
- [监控实现](../../backend/src/finintel/collection/live_poll.py)正常周期为 5 秒，临时故障、限流、身份验证和授权按各自规则处理。B 站使用已核验标准房间，先查播放状态，慢响应或指定临时异常补查房间。抖音已核验长期房间优先 `web/enter`，可独立发现 LIVE。缺少绑定、地址变化或需要复核时使用数字 UID 与当次房间 `reflow`。当次 `provider_room_id` 不写入账号绑定。
- [ADR-030](../adr/ADR-030.md) 仅规定 UID 查询的状态映射。完整成功响应缺目标或明确 `live_status=0` 可判 OFFLINE，结构损坏或异常保持 UNKNOWN。单次查询结果还需结合已跟踪场次和独立房间证据核验。保留身份、房间、凭证、租约及[匿名资源换域](../adr/ADR-145.md)约束。正式双平台完整链路按 FLOW-17 验收。

## 作品采集与系列规划

POC-03 已在获批范围验证作品通道。按 ADR-022、024、028，B 站投稿视频使用 `arc/search`，图文使用 `opus/feed/space` 和 `opus/detail`，不走动态 feed。Opus 统一为 `IMAGE_TEXT`，历史专栏形态仅记来源，不要求固定样本。抖音文章保留 `ARTICLE`。

M2-01 仍需正式适配器、持久游标、幂等导入和版本语义。ADR-037、038 的[多 P 与系列评审包](M2-preimplementation/README.md)含独立 OpenAPI 草案、迁移设计与 AT-046～052 矩阵，相关接口、表与运行逻辑尚未交付。
