# 契约批准状态与版本解释

- ARCH-01～84 全部获用户批准，所有 POC 保留。版本号 V1.0 是工程设计发布编号，不等于业务已经上线。
- 原 `openapi.yaml` 的 0.5.0-draft、`runtime-extension-v0.5.sql` 的 PROPOSAL、
  `config/ai/models.yaml` 的 proposal 等历史标记保留，表示当时实现状态。数据库设计现由
  M0-02 的 `runtime-extension-v0.6.sql`、`integrity-v0.6.sql` 和正式 Alembic
  `m002_0001`～`m002_0008` 表达；Procrastinate 已由 ADR-002 收敛为正式执行器。
- 业务接口、价格、性能、平台能力、Embedding、产品 Worker 与生产恢复仍保留 POC/
  实施 gate。数据库空库迁移、核心约束、角色隔离及 arm64 真实 PG17 已由 M0-02 执行；
  linux/amd64 与 72 小时长跑仍未通过。
- M0-04 已与 M0-03 完成正式集成：Task/Attempt、Procrastinate Worker、Recovery、
  动态 DAG 与 SSE Router 已挂载正式 FastAPI 入口，Session/CSRF/Host/Origin 和
  Compose 启动顺序已通过真实 Nginx/PG17 E2E。正式 OAS 校验和 TS 客户端生成已由
  M0-05 完成。
- M0-05 已使用 `openapi-spec-validator 0.9.0` 通过 OpenAPI 3.1.1 正式验证，使用
  `openapi-typescript 7.13.0` 生成前端类型；Task pause/resume 与 Fake Task 契约已同步，
  并通过正式子集契约测试和真实浏览器 E2E。
- ADR-016 的直播房间绑定字段和账户编辑契约已接受，但尚未修改 `openapi.yaml`、数据库
  Schema 或服务实现。M1-01 必须先完成 OAS/DTO 评审、Alembic 增量和生成类型，不能把
  `docs/architecture/live-room-binding-v2.md` 的目标字段误认为已实现接口。
- ADR-021 的正式登录态持续复用与按需扫码需求已接受，但 `credentials`/
  `auth-sessions` 目标响应仍未实现。Collector 专用数据库凭证角色、AuthSession 单飞、
  扫码复用和 CAS 写入门禁须随 M1-01 一起评审与测试，不得直接放宽通用应用角色权限。
- ADR-022 已改变 PlatformAdapter 的 B站投稿发现通道：投稿视频使用
  `/x/space/wbi/arc/search`，投稿图文使用 `/x/polymer/web-dynamic/v1/opus/feed/space`；
  `/x/polymer/web-dynamic/v1/feed/space` 不再属于 POC-03 或正式 M2-01 的发现路径。
  POC-03 离线实现已更新，正式 Adapter 仍待 M2-01。
- ADR-024 规定当前 B站 Adapter 不输出 `ARTICLE`：所有 Opus，包括详情 `type=1` 的
  历史专栏形态，统一输出 `IMAGE_TEXT`；来源 `opus_type`、`legacy_article_id` 和
  `source_major_type` 仅用于审计。抖音文章仍使用 `ARTICLE`。
- ADR-028 只调整 POC-03/CAP-07 的图文验收样本：从目标 UID 的独立 Opus feed 动态选择
  最新 `IMAGE_TEXT`，再通过统一详情 API 校验身份和正文/图片，不要求固定 Opus ID 或
  `type=1` 历史形态。该真实 POC 证据已通过；正式产品内容范围仍按 PRD、ADR-020、
  ADR-022 和 ADR-024，M2-01 的持久游标、幂等导入和版本语义尚未实现。
- ADR-025 取代人工直播间号、`MANUAL` 模式与 B站短号契约。当前只保留自动绑定：
  B站账号字段使用标准 `room_id`，抖音账号字段使用长期 `web_rid`，抖音当次
  `provider_room_id` 仅进入直播会话。正式 M1-01 API/数据库仍未实现。
- ADR-026 取代 ADR-023 的纯 HTTP 抖音直播主路径。B站直播由授权 BrowserContext 请求
  官方 API；抖音直播由授权页面自身产生 `web/enter` 响应并精确拦截 JSON。纯 HTTP
  和本地 `a_bogus` 只保留历史兼容探针。
- ADR-029 部分修订 ADR-027：抖音先保存 `sec_uid` 和数字主播 UID，按数字 UID 查询
  `LIVE/OFFLINE/UNKNOWN`；未开播允许 `web_rid=null`，开播后由当次
  `provider_room_id` 经首方 reflow 校验并解析长期 `web_rid`，再进入 `web/enter`。
  POC-03 离线契约已更新，正式 M1-01/M1-02 仍需按该顺序实现。
- ADR-030 细化抖音 UID 状态响应：`status_code=0`、有效 `user_live` 分组、目标 UID
  缺失或 `live_status=0` 时为 `OFFLINE`；空 `data`、结构损坏和异常保持 `UNKNOWN`。
  POC-03 离线实现已更新为批准语义，正式契约仍由 M1-01/M1-02 落地。
- ADR-037/038 已接受，且已在
  `docs/development/M2-preimplementation/` 形成数据库迁移、OpenAPI/DTO、任务幂等和
  AT-046～052 验收矩阵的预实施评审包。该目录中的 `openapi-proposal.yaml` 是独立
  3.1.1 草案，尚未合入正式 `openapi.yaml`；数据库目标表和数值均未迁移，运行时代码仍
  未实现，不得据此宣称多 P、系列候选或用户确认 API 可用。
- 真正运行实现后更新契约版本、生成代码、迁移、兼容性及回归。未通过 OAS 官方规范检查及实际 HTTP 测试不能称API已实现。
