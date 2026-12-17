# M1-01 · 双平台网页绑定与恢复

2026-12-17。依据 ADR-029、030、040，覆盖 AT-018、031、039、041 和 UI-033～035 的离线路径。验收状态为 `mock_only`。

## 网页实测

- 在新建的博主档案选择平台、填入合成主页，授权前提交按钮禁用。通过右下角的授权面板看到二维码图片，合成页面模拟手机确认后，按账号核验并绑定。测试未拦截或伪造前端的 API 响应。
- 同一博主绑定 B站 UID 91，标准房间号 123，最近检查为未开播。抖音 test-user 绑定长期地址 222，最近检查为直播中。直播监控先选择 B站，再切换至抖音。刷新后只有抖音被选为直播平台，两边的作品监控都开启。
- 保留临时数据库，重启 API 与 Collector，再用新浏览器会话从博主列表进入详情。检查两平台连接均成功复用授权，没有显示新的扫码图片。两次重新解析接口均返回 200，页面显示对应的房间和开播状态。
- 仅撤销本地抖音授权，取消首次扫码并刷新页面。B站仍能复用授权。再次对抖音合成扫码、刷新并检查连接成功。两条账号、长期标识和监控设置保持原状。

## 范围和复现

scripts/test_m101_compose.sh 新增 web 模式，使用 deploy/ci/m101-web.compose.yaml 叠加[临时授权配置](compose-auth.md)。在全新项目内启动 PG17、迁移和恢复任务、API、Collector、Worker、Scheduler、Nginx。浏览器测试进程使用无密钥的临时 Collector 镜像实例，只共享 Nginx 内部网络。使用只读挂载的本次前端构建结果及源码，本轮没有重建发布镜像。仅内部网络，无宿主机端口发布。Worker 和 Scheduler 仅验证启动，未执行录制或付费任务。

scripts/m101_compose_web.py 驱动网页。scripts/m101_platform_fixture.py 复用原有合成平台响应，默认不模拟扫码确认。只有 scripts/m101_compose_collector.py 的 web 测试分支启用合成确认。scripts/m101_joint.py 与 scripts/m101_platform_browser.py 使用同一套默认响应。

| 目录 | 命令 | 结果 |
|---|---|---|
| 根目录 | `bash scripts/test_m101_compose.sh web` | 退出 0，含网页绑定、重启复用、撤销和恢复。Vite 提示主包约 818 kB |
| 根目录 | `M101_JOINT=1 bash scripts/test_m101_db.sh` | 退出 0，9 项 PG17 和 2 项浏览器联合测试通过 |
| 根目录 | `bash -n scripts/test_m101_compose.sh` | 退出 0 |
| backend | `MYPYPATH=tests/integration:../scripts uv run --offline --isolated --frozen --extra browser mypy src tests ../scripts/m101_{joint,compose_web,compose_collector,platform_browser,platform_fixture}.py` | 退出 0，131 个文件 |
| backend | `.venv/bin/ruff check ../scripts/m101_{joint,compose_web,compose_collector,platform_browser,platform_fixture}.py` 和同范围 `ruff format --check` | 均退出 0 |

## 未验收与回退

临时项目已关闭，可能保留项目专用套接字卷。不涉及正式迁移。回退可移除 web 测试分支与叠加配置，同步还原共享测试响应的导入。未更新常驻服务，未触碰已有博主数据。模拟撤销和重新授权不能证明真实平台凭据自然过期后的行为。下一步可离线审查常驻运行配置、浏览器网络边界及回退步骤。常驻安全配置、真实登录和真实账号操作需要另行授权。
