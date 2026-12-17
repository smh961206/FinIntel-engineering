# M1-01 · 隔离 Compose 授权通道验收

2026-12-17，按 ADR-040 离线验证。受限配置下的容器浏览器与通道离线验证通过，平台验收仍为 `mock_only`。不据此放行 CAP-01、AT-018 或真实平台绑定。

## 实际边界

- deploy/ci/m101-auth.compose.yaml 仅供 scripts/test_m101_compose.sh 在随机项目下使用，不直接叠加至常驻项目。使用本机已缓存镜像并将当前 backend/src 只读挂载至 API、Collector。DB 用临时内存盘，初始化随机密钥。启动前检查项目、密钥路径、卷、网络与端口。未构建发布镜像，未发布主机端口，没有接入外网或真实平台。
- 授权 API 使用 create_auth_app 工厂。backend/src/finintel/healthcheck.py 增加只供 Collector 使用的授权通道探测，三秒内执行现有 ready 命令。API 自身的数据库健康检查独立。backend/src/finintel/entrypoints/auth_collector.py 增加 SIGTERM 和 SIGINT 的退出处理。默认 Compose 入口未改。
- scripts/m101_compose_collector.py 在 browser 模式下只拦截合成扫码页。channel 模式须显式选择，使用固定 PNG 的协议适配器，不启动浏览器，不能确认登录。两者不会自动互相回退。scripts/m101_compose_probe.py 在 API 容器内检查接口，不输出登录态和图片。

## 首次验证（默认容器限制）

| 执行位置及命令 | 退出码 | 结果 |
|---|---|---|
| 根目录 `bash scripts/test_m101_compose.sh browser` | 1 | 迁移、恢复成功，Chromium 启动报 No usable sandbox，Collector 未就绪，API 未放行 |
| 根目录 `bash scripts/test_m101_compose.sh channel` | 0 | 临时 PG17、授权路由、通道探测、扫码预览、停机与两种重启恢复通过 |
| backend `.venv/bin/pytest -q -m 'not integration'` | 0 | 117 通过，46 未选中，Starlette 测试客户端弃用提示 |
| backend `uv run --offline --isolated --frozen --extra browser mypy src tests ../scripts/m101_compose_collector.py ../scripts/m101_compose_probe.py` | 0 | 128 个文件 |
| backend `.venv/bin/ruff check src/finintel/{entrypoints/auth_collector,healthcheck}.py ../scripts/m101_compose_*.py` 及同范围 `ruff format --check` | 0 | 4 个文件 |
| 根目录 `bash -n scripts/test_m101_compose.sh` | 0 | 脚本语法检查 |

API 以 UID 10001 运行，授权目录 0700、套接字 0600、API 只读挂载，未挂入 Collector 密钥及专用口令。停机时凭据接口返回 503，模拟接口返回 404。首次通道测试把正常退出也预期为 expired，退出 1。核对 ScanSessions.close 和 expire_orphans 后拆成两条断言，正常退出后为 cancelled，SIGKILL 重启后为 expired。原键重放保持同一会话标识，旧图片均返回 404。

## 初始阻塞与历史沙箱证据复查

临时容器为 linux/arm64，非 root，禁提权，丢弃所有 capabilities，Docker 内置 seccomp 生效。无网络诊断容器执行 `unshare --user true` 返回 Operation not permitted。该结果提示命名空间创建受限，尚未定位唯一原因。没有关闭 Chromium 沙箱或放宽运行限制。

历史 POC-03 的 poc/POC-03/finintel_poc03/browser_smoke.py 调用 launch(headless=True)，结果中的 sandbox_disabled 固定为 False。本机 Collector 镜像内 Playwright 驱动在 chromiumSandbox 不为 true 时会追加关闭沙箱的参数。因此历史字段不足以证明实际启用沙箱，不能替代本次验收。未回写旧证据，也未据此断定历史容器的具体启动参数。应在单独的 POC-03 复查中补充实测。

补查 poc/POC-03/finintel_poc03/budget_guard.py 和 stage_b2.py 的启动点也未显式指定 chromium_sandbox=True。未重新运行这些平台采集入口，未修改 POC-03 代码或原结论。后续如复用其启动逻辑，须先显式启用并独立验证沙箱。

## 2026-12-17 · 受限 seccomp 复验

用户批准仅在无外网临时 Collector 试验，见 ADR-040。scripts/test_m101_compose.sh 只对 browser 模式叠加 deploy/ci/m101-sandbox.compose.yaml。channel 模式沿用 Docker 默认限制。预检确认 UID/GID 10001、只读根、禁提权、无额外 capabilities、仅内部数据库网络及无端口发布。常驻 compose.yaml 未改。

deploy/ci/m101-seccomp.json 是独立的 Linux ARM64 系统调用白名单，替代该测试容器的内置配置，默认拒绝。除普通进程线程创建外，clone 只接受 USER、PID、USER+PID+NET 三组命名空间标志与 SIGCHLD 的精确组合。unshare 仅允许 USER，clone3 以 ENOSYS 返回。为 Chromium 自身的文件系统隔离允许 chroot。未授予容器 SYS_ADMIN 或 SYS_CHROOT，未放行 setns、mount、ptrace。配置 SHA-256 为 `86b13c480c778e05901627fbd8cc2e09350a4fc3195cf873ab3b292af2a027b5`。本轮只验证当前镜像与静态页面需要的能力，没有证明策略可跨架构或适用于真实平台。

实测时缺少 chroot 导致沙箱自检失败，缺少 PID 隔离的 clone 组合时无法创建渲染进程，移除 USER 的 clone 组合时再次出现 No usable sandbox。首次进程探测未识别空格分隔的渲染进程标题，已同时支持空格与空字节分隔，并在 scripts/test_m101_sandbox.py 增加反例。scripts/m101_sandbox.py 仅输出检查指标，不输出进程参数。验收依赖进程实际状态，不能由固定布尔值代替。

| 命令 | 结果 |
|---|---|
| 根目录 `bash scripts/test_m101_compose.sh browser` | 最终退出 0。首次启动与正常重启各观测到 1 个浏览器和 3 个渲染进程，无关闭沙箱参数，渲染进程具有嵌套 PID 和额外 seccomp 过滤器。禁提权、零有效权限、临时扫码预览及两种退出恢复通过 |
| 根目录 `bash scripts/test_m101_compose.sh channel` | 退出 0。默认安全配置下纯通道回归通过 |
| backend `.venv/bin/python -m pytest -q ../scripts/test_m101_sandbox.py` | 退出 0，9 项通过，含缺失渲染进程、关闭沙箱、隔离不足和命名空间规则回归 |
| backend `.venv/bin/ruff check ../scripts/{test_,}m101_sandbox.py`、`.venv/bin/ruff format --check ../scripts/{test_,}m101_sandbox.py` 和 `.venv/bin/mypy ../scripts/{test_,}m101_sandbox.py` | 退出 0 |
| 根目录 `bash -n scripts/test_m101_compose.sh` | 退出 0 |

## 后续与回退

没有生产迁移或常驻服务更新。脚本仅对随机项目执行 compose down 并清理自建临时目录，不执行卷删除，项目专用套接字卷可能保留。撤回测试叠加配置即可回退，默认限制下容器浏览器仍会拒绝启动。[完整网页绑定联测](compose-web.md)已在独立离线环境通过。常驻配置和真实平台验证仍需独立审核。
