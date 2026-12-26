# M1-04 · 窄屏触摸跨页回看

> 历史验收记录。下文保留当时的逐字稿定位交互和测试结果。现行[直播详情](../../design/ui-ux.md#72-实时直播)点击主题后留在时间轴，有可用录像时定位到主题起点。

2026-12-18。承接[桌面浏览器回归](browser-lookup.md)，补充 [UI-005、UI-006](../../design/ui-ux.md)。[脚本](../../../apps/web/scripts/test_live_lookup.py)沿用临时构建、独立 Chrome 上下文、浏览器沙箱和本地请求拦截。

## 实测与修正

390 × 844、320 × 640 使用移动端视口和触摸操作，1440 × 900 使用桌面鼠标。窄屏先切到时间轴，轻触主题后逐字稿重新可见。各视口验证以下两项，共 6 项。

- 连续跨两页定位。分片 51 完整进入视口，中心点没有被其他元素遮挡。检查页面、主区域、分区和分片面板横向宽度。
- 等待第三页响应期间停止查找。随后释放迟到响应，文字正常渲染，未触发选中或继续翻页。对照面板内部滚动值和面板顶部在视口中的坐标。

首轮仅检查内部滚动时通过。加严屏幕坐标检查后退出 1，在 390 像素宽度下，迟到响应引起提示换行收缩，带动逐字稿移动。[工作台](../../../apps/web/src/pages/live/LiveWorkbench.tsx)为提示预留最小高度后 6 项复测通过。仅检验合成样本和模拟触摸，未使用手机真机、真实平台、真实事件流或媒体播放。

## 命令与回退

在 backend 目录运行以下命令，最终均退出 0。首次 Ruff 检查发现复合断言，已拆分。

```bash
uv run --offline --frozen --extra browser --isolated python ../apps/web/scripts/test_live_lookup.py
.venv/bin/ruff check ../apps/web/scripts/test_live_lookup.py
.venv/bin/ruff format --check ../apps/web/scripts/test_live_lookup.py
uv run --offline --frozen --extra browser --isolated mypy ../apps/web/scripts/test_live_lookup.py
```

在 apps/web 目录执行以下命令，15 项组件测试通过，全部退出 0。

```bash
node_modules/.bin/vitest run src/pages/live/LiveWorkbench.test.tsx src/pages/LivePage.test.tsx
node_modules/.bin/tsc --noEmit
node_modules/.bin/eslint src/pages/live/LiveWorkbench.tsx --max-warnings 0
node_modules/.bin/prettier --check src/pages/live/LiveWorkbench.tsx
```

无接口或数据库变更。回退时恢复上一轮脚本和定位提示样式。
