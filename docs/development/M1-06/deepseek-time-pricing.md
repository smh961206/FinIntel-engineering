# M1-06 · DeepSeek 聊天分时与缓存计价实现与部署验收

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
- 独立临时 PG17 运行 `test_managed_service_runtime.py::test_managed_runtime_migration` 通过 1 项，验证真实数据库上的旧配置迁移、价目版本保存、发布冲突、Worker 读取和回退路径；测试容器使用随机端口和内存卷，结束即删除。

## 部署与已加载价目

- 2026-12-24 02:34～02:37（北京时间），发布目录 `data/releases/deepseek-time-pricing-c1e64662-20261224` 以当时线上 `retire-final-timeline` 快照为基线叠加本次源码、构建产物和 OpenAPI。只更新 API、主 Worker、两个批处理 Worker、Web；Collector、Scheduler、auth-egress、DB 的容器实例、启动时间、重启次数均未变化。
- 每次服务重建前执行只读录制门禁，均为 `PROTECTED=0 EXEMPT=0`，未使用申明辉豁免。部署后九个容器全部健康，API 健康接口为 `ok`、数据库模式 `m103_0002`，Web 根入口 SHA-256 为 `7122599d7653da6d3c53bdadac59f9119e9f97106b46ae289b6c7d8b30354598`。
- Flash 正式发布并加载 V2：价目 `deepseek-official-flash-20261224-tiered-v1`，高峰缓存命中/未命中输入 0.04/2 元、输出 8 元，空闲 0.02/1 元、输出 4 元。Pro 正式发布并加载 V2：价目 `deepseek-official-pro-20261224-tiered-v1`，高峰 0.30/9 元、输出 27 元，空闲 0.15/4.5 元、输出 13.5 元。两者均为每百万 Token、人民币，生效时间 `2026-12-24T02:30:00+08:00`，登记 2027 年 29 个法定节假日日期。
- `settings` 中 Flash、Pro 的 `published=2`、`loaded=2`，独立 `tariff.2` 设置可读；正式 `provider_configs` 的 Flash、Pro 均为 `enclosing_band_with_cache_v1` 对应新版本。主 Worker 最后重建，确保管理中心看到准确的 Pro 已加载状态。
- 发布后核对时暂无新的自然 DeepSeek 调用账本；未主动发起真实付费调用。部署证据保存在该发布目录的 `flash-published.json`、`pro-published.json` 及后续 `deployed.json`。

## 未测与后续

- 未主动调用真实 DeepSeek、未读取生产账单，也未进行已登录浏览器目视验收。实际供应商在边界请求上的扣款归属与最终账单仍需自然调用及授权账单样本核对。
- 发布后首个自然调用需抽查账本的 `price_version`、`time_band`、缓存依据、质量和金额；空闲且缓存分类完整的调用应为 `reported`，跨边界、生效前或分类缺失应为 `estimated`。未登记的 2028 年及以后节假日继续按工作日高峰上限处理，国务院公布新安排后应发布新价目版本补录。

## 回滚

无 DDL。回退代码前保留新价目设置、历史账本、任务和未知费用记录；旧 Worker 会忽略独立价目并使用旧固定上限。需要停用分时优惠时可回退到兼容旧 Worker 的版本；新聊天发布接口要求完整价目，不会把缺失价目静默解释为可打折。不得通过手工改写历史版本或账本回滚费用。
