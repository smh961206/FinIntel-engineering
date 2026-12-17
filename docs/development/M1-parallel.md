# M1-02、M1-03、M1-04 并行开发记录

2026-12-17，用户明确指定三项并行，M1-01 由用户单独推进。保留原任务 ID。仅本批三项使用 `offline_depends_on` 判断离线开发的前置任务，`depends_on` 继续约束正式联调和验收。POC-01、POC-04、M0-04、M0-05、M0-06 已有通过记录。M1-01 → M1-02 → M1-03 → M1-04 的正式验收顺序不变。没有新增平台或供应商权限。

| 任务 | 本轮实现与证据 | 后续工作 |
| --- | --- | --- |
| [M1-02](M1-02/README.md) | 本机 FFmpeg 合成 TS、封存批次解码、会话状态、断流区间。AT-003 部分覆盖 | 先接录制租约、进程身份检查、磁盘限额与恢复，再接正式平台守卫。AT-001/002/012/044/045 及播放器保留 |
| [M1-03](M1-03/offline.md) | 合成尾片联调、Fake ASR、乱序投影、校对保护 | 接 Task、预算、版本及 Outbox 的持久事务，验证 AT-004 |
| [M1-04](M1-04/workbench.md) | UI-005/006 部分覆盖，逐字稿与时间轴独立加载，故障时保留可用内容 | PT-003 写入事务、版本切换、真实 SSE 恢复 UI-030、下播报告 AT-005 |

## 只读接口及边界

沿用已有 OpenAPI 与生成类型。登录依赖在路由组执行。列表按发现时间倒序，时间筛选左闭右开。SSE 重建快照只取未关闭会话。录像时长为已登记视频段时长之和，未写入的 AI 状态和延迟分别保持 UNKNOWN 和 null。列表、详情与快照共用 [查询](../../backend/src/finintel/live_read.py)。

[文档查询](../../backend/src/finintel/live_documents.py)按内容分页，逐字稿取当前校对稿或原始稿，锚点必须匹配原始版本、分 P 和区间，缺失返回 503。历史逐字稿清单未接入，传 version_id 返回 501。时间轴按内容和版本检索，取每条记录的主锚点，缺少 missing_ranges 明示清单时返回 503。未写入时间轴时返回 404。当前不生成模型主题，不注入演示会话。

[工作台路由](../../apps/web/src/pages/LivePage.tsx)使用 [请求适配器](../../apps/web/src/api/live.ts)，复用现有 live 与 documents 事件失效逻辑。验证只覆盖离线投影、接口模拟与缓存。尚未验证实际 PG17 表权限和数据、SSE 持久事件重放、真实浏览器、平台、付费模型及五路端到端。

## 联合检查

| 位置 | 命令 | 结果 |
| --- | --- | --- |
| backend | `.venv/bin/pytest -q -m 'not integration'` | 退出 0，200 通过、46 未选，Starlette TestClient 弃用警告 |
| backend | `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy`，范围为 recording、transcription、live_read.py、live_documents.py、main.py、ai/providers.py、runtime/snapshot.py 和 test_recording*、test_transcription* | 修正测试中的组合断言后均退出 0，14 文件 |
| apps/web | `pnpm build`、`pnpm lint` | 均退出 0，存在构建产物超过 500 kB 的提示 |
| apps/web | `pnpm test`、`pnpm exec vitest run --maxWorkers=2` | 新增 SSE 用例后默认并发有一次退出 1，M1-01 授权按钮未及时找到。降并发复测退出 0，78 通过，默认并发再次复测也退出 0，78 通过。未修改授权代码 |
| 仓库根 | `backend/.venv/bin/python scripts/validate_runtime_contracts.py` | 退出 0，仅离线契约检查 |

仓库根执行 `backend/.venv/bin/python scripts/validate_final_design.py` 退出 1。任务依赖和进度检查已通过，后续 ADR 索引检查未识别 ADR-051、ADR-052 的带说明状态。两者属于 M1-01，本批保留原文。

没有迁移或部署。回退时同步撤回本批前端路由和组件、后台只读路由、快照、Fake ASR 补充、录制与转写模块及对应测试和任务记录。保留并行的 M1-01 工作。
