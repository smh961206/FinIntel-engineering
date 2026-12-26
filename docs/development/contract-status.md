# 契约批准状态与版本解释

- ARCH-01～84 全部获用户批准，所有 POC 保留。版本号 V1.0 是工程设计发布编号，不等于业务已经上线。
- [OpenAPI](../../openapi.yaml) 的 `0.5.0-draft` 版本号和 M0-03 描述保留了早期工程背景。核对具体接口时，检查对应路由、DTO、[生成类型](../../apps/web/src/api/schema.ts)与验收证据。参考 SQL、模型配置中的提案标记仅说明各自文件的历史状态。
- M0-02 的 [DDL 设计](../architecture/database/runtime-extension-status.md)与 `m002_0001`～`m002_0008` 迁移建立了 80 张业务表的基线。[本地会话迁移](../../backend/alembic/versions/m003_0001_local_sessions.py)使其增至 82 张，[站内通知迁移](../../backend/alembic/versions/m109_0001_notices.py)使其增至 84 张。按 [ADR-002](../adr/ADR-002.md)，正式队列执行器采用 Procrastinate，其框架表单独管理。
- 当前应用要求的版本与表数以 [app_runtime.py](../../backend/src/finintel/app_runtime.py) 中的 `CURRENT_MIGRATION_REVISION` 和 `EXPECTED_BUSINESS_TABLES` 为准。正式变更沿用 [Alembic 迁移链](../../backend/alembic/versions/)。实例实际版本须另行核对。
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
- ADR-016 的长期房间绑定已纳入平台账号契约。绑定字段、状态和版本见[账号 DTO](../../backend/src/finintel/collection/creator_models.py)与[房间绑定迁移](../../backend/alembic/versions/m101_0002_room_binding.py)。绑定、重查和手填核验的范围见[直播间绑定规格](../architecture/live-room-binding-v2.md)。
- ADR-021 的凭据与扫码会话已接入[平台授权路由](../../backend/src/finintel/auth/platform_api.py)，包括 `/credentials` 和 `/auth-sessions`。M1-01 通过专用凭证角色、同平台活动扫码会话唯一约束和条件写入保护授权状态。授权复用、失效恢复和房间绑定的实测范围见 [M1-01 验收记录](M1-01/acceptance-20261218.md)。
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
- ADR-025 经 ADR-058 修订：优先自动绑定，未命中时允许手填并核验，成功后锁定，仍不支持 B站短号。
  B站账号字段使用标准 `room_id`，抖音账号字段使用长期 `web_rid`，抖音当次
  `provider_room_id` 仅进入直播会话。M1-01 已按批准范围通过。
- ADR-026 的授权浏览器路径与 ADR-102 的抖音受控签名直连分别验收。直连只适用于限定的官方请求，
  仍需身份、房间和租约核验。匿名资源换域与凭证隔离按 AGENTS.md 和 ADR-015、145 执行。
- ADR-029 部分修订 ADR-027：抖音先保存 `sec_uid` 和数字主播 UID，按数字 UID 查询
  `LIVE/OFFLINE/UNKNOWN`；未开播允许 `web_rid=null`，开播后由当次
  `provider_room_id` 经首方 reflow 校验并解析长期 `web_rid`，再进入 `web/enter`。
  以上为 UID 发现路径；已有长期房间的发现与复核需另查 M1-02 当前实现及关联 ADR。
- ADR-030 细化抖音 UID 状态响应：`status_code=0`、有效 `user_live` 分组、目标 UID
  缺失或 `live_status=0` 时为 `OFFLINE`；空 `data`、结构损坏和异常保持 `UNKNOWN`。
  M1-02 真实异常恢复及持续录制仍需独立验收。
- ADR-037/038 已接受，且已在
  `docs/development/M2-preimplementation/` 形成数据库迁移、OpenAPI/DTO、任务幂等和
  AT-046～052 验收矩阵的预实施评审包。该目录中的 `openapi-proposal.yaml` 是独立
  3.1.1 草案，尚未合入正式 `openapi.yaml`；数据库目标表和数值均未迁移，运行时代码仍
  未实现，不得据此宣称多 P、系列候选或用户确认 API 可用。
- 真正运行实现后更新契约版本、生成代码、迁移、兼容性及回归。未通过 OAS 官方规范检查及实际 HTTP 测试不能称API已实现。
