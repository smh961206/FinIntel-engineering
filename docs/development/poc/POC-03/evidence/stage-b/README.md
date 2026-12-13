# POC-03 阶段B证据

本目录只保留脱敏后的真实平台测试证据。未保存 Cookie、二维码、签名媒体 URL、页面 HTML、视频或图片文件。

- `authorization.yaml`：用户批准的平台、目标、数量和资源上限。
- `stage-b-summary.json`：阶段B总体结论与验收状态。
- `request-budget.json`：浏览器资源、平台请求、媒体请求及预算失败说明。
- `credential-storage-check.json`：真实会话密文、权限和清理结果。
- `runtime/`：脱敏后的登录、重启恢复、目标解析和作品探测结果。
- `runtime/user-supplied/`：用户提供的官方页面截图裁剪证据，证明文章、图文入口及两个直播间的当前离线观察。
- `matrices/`：B站与抖音独立能力矩阵。
- `security/`：修复前后 Docker Scout SARIF 和最终零 High/Critical 证据。
- `container/`：最终安全镜像内的 Ruff、mypy、pytest 和 sandbox 回归。
- `MANIFEST.sha256`：本目录证据哈希。

`bilibili-live-page.png` 是官方直播间公开页面截图，用于证明“房间暂未开播”；截图不是媒体流，测试结束后原始临时会话和媒体目录已删除。
