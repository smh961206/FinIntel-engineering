# M1-04 · 跨页查找主题引用

> 历史验收记录。下文保留当时的逐字稿定位交互和测试结果。现行[直播详情](../../design/ui-ux.md#72-实时直播)点击主题后留在时间轴，有可用录像时定位到主题起点。

2026-12-17。承接[引用回看](revisit.md)，依据 [UI-005、UI-006、UI-030](../../design/ui-ux.md) 和 [ADR-054 提案](../../adr/ADR-054.md) 的引用边界。

[工作台](../../../apps/web/src/pages/live/LiveWorkbench.tsx)在主题引用尚未全部定位且存在下一页时提供“跨页查找引用”。显式点击后复用[直播详情](../../../apps/web/src/pages/LivePage.tsx)的逐字稿查询与分页游标。每次最多请求 5 页，可继续查找。遇到新匹配时按主题引用顺序定位首条可唯一匹配的新增文字引用。相同分片去重，分 P 不符及锚点歧义不跳转。

点击停止、切换主题、面板、场次、时间轴修订、搜索或返回跟随都会结束本轮查找。已发出的共享请求可继续填充缓存，停止后不会触发后续翻页或定位。分页错误、无下一页或本轮重复游标时结束查找。加载失败后沿用已有逐字稿重试入口。

## 验证与回退

在 apps/web 下，检查文件为 src/pages/LivePage.tsx、LivePage.test.tsx、live/LiveWorkbench.tsx、live/LiveWorkbench.test.tsx。首次 ESLint 检查发现函数声明顺序及 Hook 依赖问题，均已调整。

- `node_modules/.bin/vitest run src/pages/live/LiveWorkbench.test.tsx src/pages/LivePage.test.tsx` 共 15 项通过，含 MSW 续页、停止、迟到、版本变更和页数上限。
- `node_modules/.bin/tsc --noEmit`、`node_modules/.bin/eslint src/pages/LivePage{,.test}.tsx src/pages/live/LiveWorkbench{,.test}.tsx --max-warnings 0`、`node_modules/.bin/prettier --check src/pages/LivePage{,.test}.tsx src/pages/live/LiveWorkbench{,.test}.tsx` 最终均退出 0。

仅验证组件、模拟请求和滚动调用。未验收真实浏览器布局、媒体跳转及实时平台。无需迁移或改动接口，回退以上组件与测试即可恢复手动翻页。
