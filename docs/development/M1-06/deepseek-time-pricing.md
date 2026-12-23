# M1-06 · DeepSeek 聊天分时与缓存计价离线验收

## 范围

按 ADR-260 修正 Flash、Pro 聊天 Token 的本地费用口径。预算预留仍按高峰、缓存未命中输入价和输出价计算最坏上限；新价目加入生效时间、北京时间高峰星期与时段、已登记法定节假日，以及高峰、空闲各自的缓存命中输入、未命中输入和输出单价。旧版固定上限配置、历史价格版本和历史账本不改写。

服务端从请求进入发送前记录 UTC 开始时间，到完整响应解析后记录结束时间。只有区间在该价目生效后、没有跨过实际价格切换点，并且供应商返回的两个输入缓存分类字段非负且合计等于输入 Token 时，才按对应时段与分类金额记为 `reported`；跨边界、价目尚未生效、缓存分类缺失或不一致按高峰、全部输入未命中的上限记为 `estimated`。官方价格页未说明跨边界归属，本实现不擅自选择发送或完成时间打折。

管理中心保留 ASR 的固定小时价。聊天旧版本只读显示为固定上限；补全完整价目后可以发布新版本。表单校验价格上限关系、时段不重叠、生效时间不晚于当前时间及节假日格式，输入的高峰未命中价和输出价同步成为顶层预留上限。

## 文件

- 计价与模型：`backend/src/finintel/ai/deepseek_pricing.py`、`deepseek_correction.py`、`models.py`、`runtime.py`。
- 版本保存与 Worker：`backend/src/finintel/ai/service_runtime.py`、`backend/src/finintel/entrypoints/worker.py`。
- 契约与页面：`openapi.yaml`、`apps/web/src/api/schema.ts`、`apps/web/src/pages/settings/ServiceRuntimeConfig.tsx`。
- 测试：`backend/tests/test_deepseek_pricing.py`、`test_real_correction.py`、`test_openapi_contract.py`、`integration/test_managed_service_runtime.py`、`apps/web/src/pages/settings/ExternalServicesPage.test.tsx`。
- 决策与索引：`docs/adr/ADR-260.md`、`docs/adr/README.md`、`docs/architecture/decisions.md`、`docs/ai/ai-runtime.md`。

## 验收证据

- 纯计价覆盖高峰、空闲、周末、法定节假日、时段边界、超长跨时段、价目生效前、缓存命中拆分、字段缺失或不一致、非法时段重叠与价格关系。适配器用可注入时钟和 HTTP 替身验证实际金额、质量、缓存 Token、起止时间和冻结价目快照。
- 保存测试确认旧 Worker 可读的版本信封与 published 设置不含 `tariff`，完整价目写入独立版本键，新 Worker 按版本重新绑定；旧配置回滚继续使用固定上限。
- `backend/.venv/bin/python -m pytest -q backend/tests/test_deepseek_pricing.py backend/tests/test_real_correction.py backend/tests/test_scene_routing.py backend/tests/test_config.py backend/tests/test_ai_providers.py backend/tests/test_openapi_contract.py --tb=short` 通过 78 项，退出码 0；含新增 OpenAPI DTO 样本契约用例。
- `backend/.venv/bin/ruff check`、`mypy` 对改动源文件通过；`backend/.venv/bin/python scripts/validate_openapi_official.py` 通过；`pnpm api:check` 通过。
- `apps/web` 的定向 Prettier、ESLint、`tsc --noEmit`、Vitest `ExternalServicesPage.test.tsx` 3 项和 Vite 构建通过。Web 测试使用合成的旧 Flash 价目，补全 6 项价格、生效时间、时段与节假日，并断言模拟发布请求。

## 未测与后续

- 未运行临时 PG17 集成套件；持久化分离由单元捕获验证，数据库绑定与 Worker 实际加载尚待安全窗口的独立临时 PG17 复核。未修改数据库结构，无迁移。
- 未发布真实价目、未部署 API/Worker/Web、未调用真实 DeepSeek、未读取生产账单，也未进行已登录浏览器目视验收。实际供应商在边界请求上的扣款归属与最终账单仍需授权样本核对。
- 下一可执行步骤是复核官方当前 Flash、Pro 完整价目和适用节假日，在管理中心发布为 Flash/Pro 新版本；待 Worker 加载且有自然调用后，抽查账本的时段、缓存分类、质量和金额。真实发布前继续遵守录制保护门禁。

## 回滚

无 DDL。回退代码前保留新价目设置、历史账本、任务和未知费用记录；旧 Worker 会忽略独立价目并使用旧固定上限。需要停用分时优惠时可回退到兼容旧 Worker 的版本；新聊天发布接口要求完整价目，不会把缺失价目静默解释为可打折。不得通过手工改写历史版本或账本回滚费用。
