# M1-04 · 工作台按主题引用回看

> 历史验收记录。下文保留当时的逐字稿定位交互和测试结果。现行[直播详情](../../design/ui-ux.md#72-实时直播)点击主题后留在时间轴，有可用录像时定位到主题起点。

2026-12-17。承接[工作台离线验证](workbench.md)，补充 [UI-005、UI-006、UI-030](../../design/ui-ux.md) 组件证据。沿用现有 DTO 和 [ADR-054 提案](../../adr/ADR-054.md) 的证据边界。

[工作台](../../../apps/web/src/pages/live/LiveWorkbench.tsx)按当前内容的主题引用顺序选择首个已加载且唯一匹配的分片。按引用 ID 去重，主题指定分 P 时核对分 P。上一条、下一条只在可用引用之间切换，单独提示不可定位数。无引用、无匹配或匹配不唯一时不按时间推测。分页未完时提示继续加载。

回看按主题键和锚点保留选择。刷新后引用重排不改变选中分片，失效时显示提示。补载、修订不主动滚动，点击重新定位才移动。媒体仍未接入工作台，不以文字定位推断媒体可播放。当前 DTO 仅提供一份文字，尚不支持版本对照。

## 验证与回退

在 apps/web 下执行。首次新增用例因两份样本正文相同导致选择器冲突，调整歧义样本的显示文本后复测。

| 命令 | 最终结果 |
| --- | --- |
| `node_modules/.bin/vitest run src/pages/live/LiveWorkbench.test.tsx src/pages/LivePage.test.tsx` | 退出 0，9 项组件测试通过 |
| `node_modules/.bin/tsc --noEmit` | 退出 0 |
| `node_modules/.bin/eslint src/pages/live/LiveWorkbench*.tsx --max-warnings 0` | 退出 0 |
| `node_modules/.bin/prettier --check src/pages/live/LiveWorkbench*.tsx` | 退出 0 |

[组件测试](../../../apps/web/src/pages/live/LiveWorkbench.test.tsx)检查显式滚动调用次数和选中状态，未验证真实浏览器布局变化、服务端推送及播放器。无 API、数据库或工作流变更。回退组件及对应测试即可。
