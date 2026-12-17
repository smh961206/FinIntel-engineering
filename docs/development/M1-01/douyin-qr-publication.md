# M1-01 · 抖音扫码发布修复离线验收

2026-12-17，依据 [ADR-051](../../adr/ADR-051.md)。范围为扫码图片的发布和撤回。状态 mock_only，真实授权仍阻塞。未访问真实平台、读取真实凭据、改动 B 站账号或重启正式服务。

## 变更及验收

- [浏览器适配器](../../../backend/src/finintel/auth/browser.py)将抖音分支交给[独立校验逻辑](../../../backend/src/finintel/auth/douyin_scan.py)。只发布与当前首方响应及画面一致的独立重绘图。原样本、整图遮挡、局部遮挡、半透明且不接收点击的遮挡、非二维码纯色 PNG、来源不符、错误响应和重复候选均不发布。截图后出现挑战也停止。
- [会话托管](../../../backend/src/finintel/auth/scan_sessions.py)支持待扫码状态撤回旧图。[前端](../../../apps/web/src/components/AuthorizationActions.tsx)定期重新取图并释放失效 URL。[前端测试](../../../apps/web/src/components/AuthorizationActions.test.tsx)核对轮换及 404 撤图。[临时库测试](../../../backend/tests/integration/test_collector_credentials.py)核对会话仍为 pending 时旧图不可取。
- [测试样本](../../../scripts/m101_platform_fixture.py)用本机 CoreImage 生成只含 M101-TEST-A/B 的二维码矩阵，在 Python 内构造 PNG，替代原 1 像素 GIF。无真实登录载荷。[遮挡回归](../../../scripts/m101_scan_occlusion.py)还验证换图、隐藏、发布后遮挡和挑战与候选 Cookie 同时出现。[双平台脚本](../../../scripts/m101_platform_browser.py)和[联合脚本](../../../scripts/m101_joint.py)只注入合成凭据。未修改已部署的测试或正式实例。

## 测试记录

下列最终命令均退出 0。Python 命令在 backend 下执行，临时库命令在仓库根目录，前端命令在 apps/web 下执行。

| 命令 | 结果 |
| --- | --- |
| `uv run --offline --isolated --frozen --extra browser python ../scripts/m101_scan_occlusion.py` | 13 个合成场景通过，原退出 2 的样本改为断言明确拒绝且没有发布 |
| `uv run --offline --isolated --frozen --extra browser python ../scripts/m101_platform_browser.py` | 双平台合成扫码、身份与房间复验、来源隔离和取消清理通过 |
| `uv run --offline --isolated --frozen --extra browser pytest -q -m "not integration"` | 170 项通过，46 项未选中，1 条 Starlette TestClient 对 httpx 的弃用警告 |
| `M101_JOINT=1 bash scripts/test_m101_db.sh` | 临时 PG17.12 凭据集成 9 项，联合测试 2 项通过，权限及迁移回退检查通过。未运行完整浏览器网页联测选项 |
| `MYPYPATH=tests:tests/integration:../scripts uv run --offline --isolated --frozen --extra browser mypy src/finintel/auth/browser.py src/finintel/auth/douyin_scan.py src/finintel/auth/scan_sessions.py ../scripts/m101_scan_occlusion.py ../scripts/m101_platform_browser.py ../scripts/m101_platform_fixture.py tests/integration/test_collector_credentials.py ../scripts/m101_joint.py` | 8 个文件通过 |
| `.venv/bin/ruff check` 与 `.venv/bin/ruff format --check`，参数同上 8 个文件 | 均通过 |
| `node_modules/.bin/vitest run` | 10 个文件，71 项通过 |
| `node_modules/.bin/tsc --noEmit`、`node_modules/.bin/eslint src/components/AuthorizationActions*.tsx --max-warnings 0`、`node_modules/.bin/prettier --check src/components/AuthorizationActions*.tsx` | 类型、规则和格式检查通过 |

首次联合验收退出 1，旧测试假定只有一个上下文，未向登录页注入合成 Cookie。改为匹配唯一登录页后重跑通过。回归脚本开发中修复了清理阶段重复抛错、样本自身替换了遮挡样式的问题；类型与规则检查问题均已修正。没有将首次失败或未选中的测试计作通过。

## 遗留风险与回退

真实响应格式、图片缩放、其他动态框架与登录跳转尚无实测。对无法证明来源或显示一致性的页面会拒绝发布。定位图案检查不是二维码载荷鉴权，检查为离散采样，不能证明任意瞬时变化均被观测到。公开页面截图从未作为新抖音分支的发布数据。此次未做真实账号测试或正式部署。没有数据库迁移。若将来需回退，先暂停抖音扫码，保留已加密凭据及审计，同步回退前后端相关变更，不能让旧的不安全截图路径重新对外服务。下一项未阻塞工作为离线审查启动与扫码响应格式的兼容样本；不扩大平台访问权限。

## 2026-12-17 20:10:48 北京时间 · 后续真实登录页隔离实测

用户另行批准 M1-01 仅实测抖音官方登录页和二维码校验，预算 0 元，不扫码、不存登录态、不重启现有服务，遇安全验证停止。与前述离线验收分开记录。**结果为 blocked，未取得二维码。**

- 运行前后 `docker ps --filter label=com.docker.compose.project=finintel-demo` 退出 0，七项服务均健康。未连接数据库、未挂载业务数据或密钥。工作区修复代码只读加载，未部署到运行中的 Collector。
- 使用 `docker run --rm -i --pull never --network none --user 10001:10001 --init --read-only --cap-drop ALL --security-opt no-new-privileges:true --security-opt seccomp=./deploy/ci/m101-seccomp.json` 启动临时 finintel-collector:linux-arm64。仅使用临时内存目录、源代码和沙箱检查脚本，真实测试另只读挂载原出口卷 finintel-demo_auth_egress。未挂载原授权通道。离线预检退出 0。真实运行再次检查 1 个浏览器、3 个渲染进程、嵌套 PID、额外过滤器、禁提权及零有效权限，通过后调用一次 BrowserAdapter.scan。探针只记录固定事件标志，首次发布回调即停止，不展示或保存图片。
- 真实探针退出 4，UTC 时间 2026-12-17T12:10:48.821683Z。结果 `unverified_source_or_display`，`login_http=200`、`added_frame=true`、`qr_requested=false`、`qr_http=null`、`validated_png=false`、`contexts_closed=true`。这说明浏览器收到了登录主文档，本次未观察到预期 get_qrcode 请求。响应格式、二维码重绘匹配、手机扫码、身份复验和重启复用均未验收。
- [保护逻辑](../../../backend/src/finintel/auth/douyin_scan.py)在 frameattached 时使本次会话失效，随后 guard 会在检查验证提示前拒绝。未采集嵌入框架内容，不能将此次结果归因为官方安全验证，亦不能判定该框架无害。未重试。
- 后续无出口挂载的隔离容器对照退出 0。相同合成页仅改变是否附加空白 iframe。无框架时保持等待，测试在 3 秒主动结束；有框架时复现相同拒绝，两组均未发布图片。该测试证明新增框架足以触发拒绝，未证明真实框架的用途。
- 本次工作区 SHA-256：browser.py 为 `9abdd99b46cca4f88b7e12c6f6fa75a95f7f9ea0a3466ed4fb55bd5e80338bde`，douyin_scan.py 为 `5dbb233721b31339fa5dae82fc11042b9b80ee736b2d97282443933c94c6df8b`。无生产迁移或回滚。下一项为离线评审框架创建、首次导航、实际可见性和安全验证提示的分类证据，保持未知即拒绝。再次实测需另行限定范围。

## 2026-12-17 20:13:20 北京时间 · 单次 iframe 分类诊断

用户同意继续一次限定为来源类别、可见性和加载阶段的真实诊断，沿用 0 元隔离条件。工作区 browser.py 与 douyin_scan.py 摘要同上。只读使用原受限出口，保留扫码适配器全部拦截。未读取框架正文、输出完整 URL、展示图片、扫码、持久化登录态或重启服务。

- 20:13:07，无出口临时容器中用隐藏和可见的两个 about:blank 子框架校准探针。成功区分 display_none 与 inside_viewport，原拦截照常拒绝，检查退出 0。
- 20:13:20，沿用上一节隔离容器参数，以临时标准输入脚本执行一次 BrowserAdapter.scan。探针退出 2，主文档 HTTP 200，记录到 load 事件，frames 为空，qr_request 为 false，适配器返回通用来源或显示状态拒绝，浏览器上下文已关闭。未观察到框架挂载事件，无法判断上次框架的来源、可见性或用途。没有再次联网尝试。
- 20:13:38，在无出口临时容器中分别模拟同页 history.replaceState 修改查询参数、文档含两个二维码候选。两组均未挂载子框架，未请求二维码，均复现相同通用拒绝，检查退出 0。两者只是可能原因，不能推断真实页面采取了哪一种行为。
- 实测前后只读检查 finintel-demo 七项服务均健康。无生产迁移和回滚，临时容器自动移除。

**修正判定**：上一轮新增框架足以触发保护，但不能据此解释所有拒绝。本次未确认真实安全验证提示，也没有证据支持放行 iframe。建议先离线为不同拒绝点分配内部脱敏原因码，记录首次触发原因，区分主文档变化、框架、额外页面、候选冲突、图片来源和已知验证提示，不记录原始 URL、页面内容或凭据。真实原因与出码仍待验。
