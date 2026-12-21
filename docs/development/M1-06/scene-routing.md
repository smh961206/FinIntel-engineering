# M1-06 · 场景模型分配离线验收

## 使用方式

系统设置 → 外部服务 → 模型分配，搜索 PT 编号或场景名称。调整默认模型、思考、输出和超时后完成编辑，再发布策略。策略历史支持载入草稿。A 股仍共用唯一单选来源，同花顺或 Tushare，长桥独立。选源、调用准入、价格、供应商授权分别生效。

场景列表从提示词清单读取 26 项。PT-025 和 PT-026 为受控试用，分别用于实时校对、语义分段。其余为离线或规划，允许预设，不会激活真实调用。视觉场景仅允许 Flash。ASR 使用专用接口。调用量和费用按 AgentRun 场景、模型和币种汇总已入账真实记录，按预留编号去重计次。待对账项另见调用记录。提示词真实 A/B 两侧共用手动指定的模型，缺省 Flash，计入原场次预算。

默认固定模型。自动升级由用户在同一场景对照同输入、同提示词下的两组输出，录入判定。只保存编号 SHA-256 摘要和判定，单场景上限 100 组。本机或 HTTPS 可计算摘要。评测记录来自人工，系统不证明两份输出来源。Pro 胜场多于 Flash 后可设正整数阈值，编译后消息正文字符数达到阈值时直接选 Pro，0 表示关闭。一次运行的修复轮次保持模型不变。调整提示词或价格后建议重新评测。人工评测不替代提示词发布门槛。

## 运行边界与回滚

- 现有 Flash、ASR 价格保持不变。Pro 不预设价格，需通过服务详情填写经审核的价目，复用共享密钥。仅完成 POC、明确授权并配置试用场次后，才允许 Worker 设置 FININTEL_PRO_AUTHORIZED=true。默认关闭。仅修改模型分配不会自动开启 Pro。试用切换要求 Worker 已加载 Pro，真实文字处理任务未完成时拒绝变更试用路由。
- 沿用 AT-015、DB-09、AI-12。每次任务执行使用已发布策略并冻结模型、策略版本和参数，授权、预算、任务上限和禁用策略仍独立生效。没有改 Prompt 或输出 Schema，没有 DDL、正式配置写入、密钥轮换或新增付费调用。
- 业务回滚可载入历史策略并重新发布。降级旧程序前先排空真实任务，在新版本恢复默认路由并确认当前策略没有 routes，禁用 Pro 授权。旧程序不能解析含新字段的历史策略和 Pro 评测记录，保留历史数据，优先用兼容新字段的版本回滚。

## 改动与验证

- API 与运行代码涉及 openapi.yaml、生成的 schema.ts、ai/scene_routing.py、service_admin.py、service_policy.py、service_runtime.py、runtime.py、models.py、deepseek_correction.py、prompt_review.py、config/loader.py、config/models.py、entrypoints/worker.py。
- Web 使用现有 shadcn/ui、Tailwind CSS 和弹窗，在 ExternalServicesPage、SceneRoutes、sceneValidation、ServiceRuntimeConfig 和 PromptReviewPanel 中接入。并行中的弹窗和提示词页面修改保留。
- backend 运行 `.venv/bin/python -m pytest -q tests/test_{ai_providers,scene_routing,real_correction,config,ai_prompts,openapi_contract}.py --tb=short`，70 项通过，退出 0。模拟数据库及 HTTP 验证 PT-025 条件升级、手动选模、参数冻结、单次请求和结算。Ruff 检查涉及的后端文件和 mypy 检查 30 个文件通过。FastAPI 路由构建和 OpenAPI 场景样本校验通过。
- apps/web 运行 `node_modules/.bin/vitest run --maxWorkers=1 src/pages/settings/ExternalServicesPage.test.tsx src/pages/PromptsPage.test.tsx`，3 项通过。tsc --noEmit、涉及页面 ESLint 和 node scripts/generate-api.mjs --check 均退出 0。页面采用 MSW 模拟发布，未验证真实 Worker 加载。
- 只读门禁发现奇点财情 B 站、李大霄 B 站和抖音的直播监控受保护，仅申明辉 B 站监控豁免。未部署。待空闲窗口以独立临时 PG17 分别执行 test_external_service_admin.py、test_managed_service_runtime.py 和 test_real_correction_pipeline.py，核对策略冲突、价目、已加载版本、预算和实际账本聚合。浏览器及真实供应商未验收。
