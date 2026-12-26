# REST 接口查找

基址为 `/api/v1`。路径、方法、参数、operationId 和 DTO 查 [OpenAPI](../../openapi.yaml)。按路径或 operationId 搜索即可，无需维护第二份操作表。该契约包含规划接口。实际注册由 [FastAPI 入口](../../backend/src/finintel/main.py) 在启动时按配置装配。

| 查找范围 | 实现入口 |
|---|---|
| 会话、登录、健康检查 | [main.py](../../backend/src/finintel/main.py) |
| 平台凭据、扫码、本人验证 | [platform_api.py](../../backend/src/finintel/auth/platform_api.py) 需启用授权通道。默认 Fake 使用[模拟路由](../../backend/src/finintel/auth/fake_api.py) |
| 博主、账号、房间核验、下播安排 | [creator_api.py](../../backend/src/finintel/collection/creator_api.py) |
| 直播监控、场次与阅读 | [live_read.py](../../backend/src/finintel/live_read.py)、[live_documents.py](../../backend/src/finintel/live_documents.py) |
| 直播回放、归档 HLS | [playback.py](../../backend/src/finintel/recording/playback.py) |
| 任务、诊断、重新处理、快照与 SSE | [runtime/api.py](../../backend/src/finintel/runtime/api.py) |
| 提示词、词库、外部服务 | [prompt_admin.py](../../backend/src/finintel/ai/prompt_admin.py)、[glossary_api.py](../../backend/src/finintel/transcription/glossary_api.py)、[service_admin.py](../../backend/src/finintel/ai/service_admin.py) |
| 站内通知与巡检状态 | [notice_api.py](../../backend/src/finintel/notice_api.py) |

例如，直播整场总结读取 `GET /contents/{content_id}/live-summary`。研究消息、周期报告、导出和通用媒体等接口需另查对应任务的实施范围。已有路径也可能只实现部分参数，逐字稿历史版本参数目前返回 501。

变更前先评审 [API 约定](api.md)、机器契约和样本，再运行 `pnpm --dir apps/web api:generate`。校验使用 `pnpm --dir apps/web api:check` 和[后端契约测试](../../backend/tests/test_openapi_contract.py)。生成成功只能证明类型同步。
