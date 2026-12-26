# M1-04 · 工作台跨页定位浏览器回归

> 历史验收记录。下文保留当时的逐字稿定位交互和测试结果。现行[直播详情](../../design/ui-ux.md#72-实时直播)点击主题后留在时间轴，有可用录像时定位到主题起点。

2026-12-17。承接[跨页查找](cross-page.md)，补充 [UI-005 和 UI-006](../../design/ui-ux.md) 证据，遵循 [ADR-054 提案](../../adr/ADR-054.md)。

[回归脚本](../../../apps/web/scripts/test_live_lookup.py)将 Vite 应用构建到临时目录，Playwright 启动本地 Chrome，显式启用 Chromium 沙箱，每例创建独立上下文并禁用 Service Worker。全部页面请求由本地拦截器响应，未启动 HTTP 服务或连接业务数据库。未识别请求会中止并使测试失败。

## 实测结果

1440 × 900 视口下两例通过。每页 25 条，初次请求及续页游标分别为 0、25、50。

- 首次打开时间轴主题，点击跨页查找。第二次续页命中第 51 号分片，选中状态正确，逐字稿面板发生实际滚动，目标文字进入视口。
- 在第二次续页响应返回前停止。随后释放响应，文字已进入页面，未产生选中条目，面板滚动位置与停止时一致，未继续请求下一页。

在 backend 目录运行以下命令。首次尝试 Playwright 默认浏览器退出 1，缓存仅有 1255，锁定版本需要 1259。改用已安装的 Chrome 后退出 0。首次从仓库根目录格式化未套用 backend 的行宽规则，切换目录重新格式化后下列静态检查均退出 0。

```bash
uv run --offline --frozen --extra browser --isolated python ../apps/web/scripts/test_live_lookup.py
.venv/bin/ruff check ../apps/web/scripts/test_live_lookup.py
.venv/bin/ruff format --check ../apps/web/scripts/test_live_lookup.py
uv run --offline --frozen --extra browser --isolated mypy ../apps/web/scripts/test_live_lookup.py
```

仅验证合成响应和桌面浏览器文字回看。未覆盖实际事件流、移动端布局、真实账号和媒体播放。本轮不改业务代码、接口或数据库，回退时撤下脚本即可。
