# M3-00 已接入 AI 场景的提示词集中管理

> 以下为各次交付时的实施与验收记录。首期模板数量、分组和入口只适用于当次版本。当前可见范围见[入口与阶段清单](../../design/web-current.md)，交互见[提示词工程](../../design/ui-ux.md#711-提示词工程)。模板登记、显示和真实调用分别核对。

日期：2026-12-21（北京时间）

## 交付范围

- 入口 /prompts 及 /prompts/:templateId。使用现有导航、页面标题、shadcn/ui 风格组件及 Tailwind CSS。按受控试用、离线接入、公共层和规划模板展示已导入的 26 个任务及 2 个公共层模板。
- PT-025、PT-026 优先展示，PT-001、PT-002、PT-003、PT-010、PT-020 显示离线接入。登记的接入状态不代表真实供应商可用或已获场次授权。
- 支持搜索、版本查看、正文及修改说明编辑、追加审阅草稿、发布基线对比、模型角色/变量/Schema、用户 JSON 样本本地编译预览、未保存修改的切换与关闭确认。
- API 复用现有表及 PromptVersionService。审阅草稿追加版本，通过模板行锁、最新基线冲突检查、事务内幂等回执及审计保障一致性。旧版 save_draft 调用不会修改独立审阅草稿。预览不创建 AgentRun、不调用模型或工具。
- 保留 M3-01 的 M2-05 依赖与完整历史样本评测、A/B、发布回滚、运行日志和真实质量验收。

## 文件

- 后端：backend/src/finintel/ai/prompt_admin.py、prompts.py、resources.py、backend/src/finintel/main.py。
- 前端：apps/web/src/pages/PromptsPage.tsx、apps/web/src/api/prompts.ts、apps/web/src/appRouter.tsx、apps/web/src/components/AppShell.tsx、navigation.tsx、生成的 API 类型。
- 契约和模板：openapi.yaml、tests/contracts/api-examples.json、prompts/manifest.yaml。
- 测试：backend/tests/integration/test_prompt_admin.py、test_ai_runtime_integration.py、apps/web/src/pages/PromptsPage.test.tsx、apps/web/scripts/test_prompts_browser.py、测试 API fixture。
- 规划：ADR-158、PRD FR-10、UI 7.11、提示词技术设计 §6、backlog、progress、roadmap 以及验收追踪。

## 验收证据

| 验收 | 范围与结果 |
|---|---|
| AI-04 | 临时 PG17 实际运行成功。28 个模板导入、状态分类、认证和 CSRF、独立草稿、幂等、并发基线冲突、历史版本、旧服务兼容、正式版本隔离，既有发布回滚测试通过。 |
| AI-05 | 5 项编译单测、临时 PG17 编译接口及 34 个 AI Schema 检查通过。编译检查宿主安全边界、可信/不可信数据隔离、必填变量及已登记 Schema。 |
| UI-019 | 非法模板与缺变量由 API 返回 422；前端显示编译错误。首期 Schema 只读，完整质量评测在 M3-01。 |
| UI-026 | MSW 组件测试及隔离 Chrome 在 1440×900、390×844 验证草稿编辑、版本对比、编译展示、标签关闭确认。 |

| 实际命令 | 结果 |
|---|---|
| backend/.venv/bin/ruff check（本任务 Python 文件） | 退出码 0 |
| cd backend && .venv/bin/mypy src/finintel/ai/prompt_admin.py src/finintel/ai/prompts.py src/finintel/ai/resources.py src/finintel/main.py | 退出码 0 |
| cd backend && .venv/bin/python -m pytest -q tests/test_ai_prompts.py | 5 passed，退出码 0 |
| 临时 PG17 Alembic upgrade head、apply-queue-schema、grant-runtime 后，M301_PROMPT_TEST_DSN 和 M006_APP_ASYNC_DSN 指向端口 55487 的独立测试库运行 tests/integration/test_prompt_admin.py 及 test_ai_runtime_integration.py::test_prompt_seed_upgrade_preserves_user_edits_publish_rollback_and_diff | 2 passed，退出码 0，临时容器已移除 |
| apps/web pnpm build、指定本任务文件 eslint、pnpm api:check | 均退出码 0，Vite 提示既有大型 chunk 警告 |
| apps/web pnpm exec vitest run src/pages/PromptsPage.test.tsx src/components/PageHeader.test.tsx src/pages/SettingsPage.test.tsx src/stores/layoutStore.test.tsx src/pages/GlossaryPage.test.tsx | 35 passed，退出码 0 |
| backend/.venv/bin/python apps/web/scripts/test_prompts_browser.py | Chromium 沙箱开启，完全拦截请求使用合成响应，桌面/手机通过，无外部请求 |
| backend/.venv/bin/python scripts/validate_openapi_official.py、scripts/validate_ai_contracts.py、scripts/validate_runtime_contracts.py | OAS 3.1.1 通过（131 paths、145 schemas），26 个任务模板、34 个 AI Schema、14 个工具及 61 个契约样本静态验证通过 |

## 录制保护、迁移及回滚

实际部署只读门禁覆盖未结束直播会话、LIVE/UNKNOWN/曾 LIVE 的监控、未结束录制运行、有效租约。首次检查四类对象均为空；随后三次临时 PG17 测试启动前复查非豁免对象均为零。未使用豁免。所有测试均使用本地 Fake、合成响应或独立临时 PG17，真实付费调用为零。

设计静态检查在正式工作区的运行期 secrets 目录打包检查处退出，隔离源码视图复跑通过，验证 58 个任务及 195 个验收/POC ID、158 个 ADR 的依赖、证据与映射。未读取或移动运行期凭证。

本轮未部署、重启、停止或替换正式服务。结束时只读 Docker 状态显示正式 web、API、Worker、Collector、Scheduler、认证出口、DB 均健康，独立测试容器已移除。未进行正式库写操作、迁移或媒体改动。本任务无需迁移。应用回退可恢复原模板路由，保留已存审阅草稿。实际生产客户端渲染、真实样本质量及付费评测待后续授权和验收。工作区存在并行开发改动，本轮保持独立修改，未混合提交。

## 下一工作项

M3-01 依赖 M2-05。完成独立历史样本运行、发布/回滚门禁、A/B、调用日志和实际费用、重跑与旧任务版本锁定验收。
