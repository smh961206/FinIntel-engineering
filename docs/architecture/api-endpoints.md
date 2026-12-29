# REST 接口查找

先查[当前注册清单](api-current.md)，按配置区分通用、授权通道、Fake、测试专用和仅有契约的操作。基址为 `/api/v1`。参数、operationId 和 DTO 查 [OpenAPI](../../openapi.yaml)。该契约包含规划接口。

| 查找范围 | 实现入口 |
|---|---|
| 会话、登录、健康检查 | [main.py](../../backend/src/finintel/main.py) |
| 平台凭据、扫码、本人验证 | [platform_api.py](../../backend/src/finintel/auth/platform_api.py) 需启用授权通道。默认 Fake 使用[模拟路由](../../backend/src/finintel/auth/fake_api.py) |
| 博主、账号、房间核验、下播安排 | [creator_api.py](../../backend/src/finintel/collection/creator_api.py) |
| 直播监控、场次与阅读 | [live_read.py](../../backend/src/finintel/live_read.py)、[live_documents.py](../../backend/src/finintel/live_documents.py) |
| 直播回放、归档 HLS | [playback.py](../../backend/src/finintel/recording/playback.py) |
| 任务、诊断、快照与 SSE | [runtime/api.py](../../backend/src/finintel/runtime/api.py) |
| 提示词、词库、外部服务 | [prompt_admin.py](../../backend/src/finintel/ai/prompt_admin.py)、[glossary_api.py](../../backend/src/finintel/transcription/glossary_api.py)、[service_admin.py](../../backend/src/finintel/ai/service_admin.py) |
| 系统概况、存储与备份、运行设置 | [system_api.py](../../backend/src/finintel/system_api.py) 注册读取和单项保存 `/system/runtime-settings`，生效规则见 [ADR-336](../adr/ADR-336.md) |
| 站内通知与巡检状态 | [notice_api.py](../../backend/src/finintel/notice_api.py) |

例如，直播整场总结读取 `GET /contents/{content_id}/live-summary`。研究消息、周期报告、导出和通用媒体等接口需另查对应任务的实施范围。已有路径也可能只实现部分参数，逐字稿历史版本参数目前返回 501。

变更前先评审 [API 约定](api.md)、机器契约和样本，再运行 `pnpm --dir apps/web api:generate`。校验使用 `pnpm --dir apps/web api:check` 和[后端契约测试](../../backend/tests/test_openapi_contract.py)。生成成功只能证明类型同步。

## 更新与核对

[清单生成器](../../backend/tests/api_inventory.py)在 [FastAPI 入口](../../backend/src/finintel/main.py)的 lifespan 装配业务路由后枚举实际路径和方法。按运行模式分别检查有无授权套接字，指定授权通道时优先走授权分支。两个仅供[离线集成检查](../../scripts/m004_integration_check.py)调用的 Fake 控制操作单列，不导出到客户端。

在仓库根目录运行以下命令。第一条刷新清单，复核差异后用第二条验证。默认 pytest 只读核对清单、重复注册、operationId 和声明的成功状态码。

```sh
FININTEL_WRITE_API_DOCS=1 backend/.venv/bin/python -m pytest -q backend/tests/test_openapi_contract.py -k api_inventory
backend/.venv/bin/python -m pytest -q backend/tests/test_openapi_contract.py
```

检查使用隔离运行上下文和仓库配置。只切换路由装配条件，不连接数据库、套接字或真实平台。数据库迁移、授权、完整参数支持及真实 HTTP 行为须由对应业务测试另验。
