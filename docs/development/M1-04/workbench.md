# M1-04 直播工作台组件离线验证

> 历史验收记录。下文保留当时的逐字稿定位交互和测试结果。现行[直播详情](../../design/ui-ux.md#72-实时直播)点击主题后留在时间轴，有可用录像时定位到主题起点。

2026-12-17，部分实现。组件 [LiveWorkbench](../../../apps/web/src/pages/live/LiveWorkbench.tsx) 消费已有 OpenAPI 生成的 LiveSession、TranscriptSegment 和 Timeline。调用方按会话 ID 设置组件 key，负责数据读取、错误处理和会话切换。测试样本仅存在于 [组件测试](../../../apps/web/src/pages/live/LiveWorkbench.test.tsx)。

- UI-005 覆盖离开末尾后暂停跟随、按分片 ID 去重和新增计数、返回末尾。新增数量按回看起点之后首次出现在当前已加载集合中的分片计算，包括补载分片。
- UI-006 仅依据当前内容时间轴的锚点和分 P 定位文字，支持已载入文字的字面量搜索。展示服务端缺口和媒体未接入原因。没有可信时间映射时不跳转播放器。
- 窄屏支持切换逐字稿、时间轴、缺口与回放。宽屏各面板独立滚动。主题点击后显示逐字稿。

在 `apps/web` 执行以下命令。

| 命令 | 退出码与结果 |
| --- | --- |
| `pnpm exec vitest run src/pages/live/LiveWorkbench.test.tsx` | 0，4 项通过，jsdom 组件范围 |
| `pnpm exec eslint src/pages/live/LiveWorkbench*.tsx --max-warnings 0` | 0 |
| `pnpm typecheck` | 0 |

组件测试未覆盖真实浏览器布局、完整 SSE 断线恢复、PT-003 生成、原始和校对版本切换、媒体回放、情报核验、尾片报告与索引。UI-030、AI-06、FLOW-05、AT-005 不能据此通过。无数据库迁移。回滚时先移除路由页对组件的引用，再撤回组件和测试。

## 路由与分页

[路由测试](../../../apps/web/src/pages/LivePage.test.tsx) 使用 App、React Query 和 MSW。验证列表翻页进入详情，时间轴失败仍可查看转写，重试时间轴不会重复请求逐字稿。逐字稿续页错误时保留已读内容及主题，重试使用相同游标，合并后去重。会话平台状态与延迟未知时保留未知。仅离线 HTTP 模拟。

在 `apps/web` 执行 `pnpm exec vitest run src/pages/LivePage.test.tsx` 退出 0，两项通过。`pnpm exec eslint src/pages/LivePage.test.tsx --max-warnings 0`、`pnpm typecheck` 均退出 0。
