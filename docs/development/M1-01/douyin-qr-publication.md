# M1-01 · 抖音扫码发布修复离线验收

2026-12-17，依据 [ADR-051](../../adr/ADR-051.md)。范围为扫码图片的发布和撤回。状态 mock_only，该阶段尚未验收真实授权，后续进展见[当前部署记录](controlled-deployment.md)。未访问真实平台、读取真实凭据、改动 B 站账号或重启正式服务。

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

## 2026-12-17 · 首次拒绝原因与同址更新复验

用户分别批准两轮，每轮最多两次 0 元登录页诊断。四次均沿用上文受限容器参数，工作区源代码只读挂载，执行 [m101_qr_diagnostic.py](../../../scripts/m101_qr_diagnostic.py) 的 `--live-once`。每次确认 Chromium 沙箱后通过 BrowserAdapter.context 运行 DouyinScan，发布回调只负责终止，不输出图片。四次均退出 2，主文档 HTTP 200，未观察到二维码请求，上下文均回收。授权次数已用完。

| 阶段 | 第一次 | 第二次 |
| --- | --- | --- |
| 仅加首次拒绝分类 | navigation | navigation，根地址导航两次，文档请求共两次 |
| [ADR-052](../../adr/ADR-052.md) 同址更新后 | frame_attached，结束时已无子框架 | frame_attached，挂载、空白导航、异源文档请求、非空白导航、移除 |

后两次均观察到两次根地址导航、共三个文档请求。异源请求事件不能证明出口放行、响应成功或框架执行了验证。无法确认框架用途和真实二维码格式。未放行框架、未部署、未操作真实账号、未访问目标主页、未迁移正式库。两轮均未进入本人操作。ADR-049、050 的显示与输入隔离门槛仍保留。

### 离线证据

- 无出口的同一临时容器运行 `python /probe/test.py`（挂载上述诊断脚本，不加真实模式参数）。首次新增回归退出 1，合成脚本用 replaceChildren 移除了验证提示，改用 append 后 14 组退出 0。最后加入短暂挂载后移除的负例，15 组退出 0。即使随后合成二维码响应成功，仍拒绝发布。覆盖裸 Base64、带前缀 PNG、错误响应、文档类型、同址重载、重复导航、查询变化、请求后导航和提示共存等。不能证明采样间隔内短暂出现的提示都可见。
- backend 目录执行 `uv run --offline --isolated --frozen --extra browser python ../scripts/m101_scan_occlusion.py` 退出 0，13 组通过。同一前缀运行 `python ../scripts/m101_platform_browser.py` 退出 0，双平台合成流程通过。
- `M101_JOINT=1 bash scripts/test_m101_db.sh` 退出 0，临时 PG17 凭证测试 9 项、合成联合测试 2 项通过，含恢复、房间状态及权限保护。真实开播与凭证过期恢复仍待验。
- 用户已确认有独立测试身份并提供公开主页。真实演练需独立环境及本人操作，保留主账号。下一步在离线环境区分被出口拒绝的子文档与成功加载的子文档，未知框架继续拒绝。没有批准转播验证画面或放宽网络策略。

补测子文档返回 200 与本地路由中止两种情况，同一无出口命令共 17 组退出 0。两组都可观察到非空白导航，只有前者观察到子文档 HTTP 200，后者观察到 requestfailed。两者均保持 frame_attached 拒绝。本次真实样本未收集该细分指标，不能根据非空白导航判断加载成功。

用户期望的交接为原会话弹窗供本人验证，随后回到产品扫码。沿用 [ADR-049](../../adr/ADR-049.md) 候选流程。仅已核实的官方验证页可以请求本人操作，未知框架不弹窗。操作期间暂停出码，结束时先撤销输入权，再在同一上下文重新核验登录页和当轮二维码。只向产品交付核验后的重绘图。验证消失不等于授权成功。若关闭、超时或来源改变则终止。当前缺少可信单窗口显示和输入隔离，未启用。下一步离线验证独立窗口身份、失焦回收和输入权交接，保留原有出口规则。

## 2026-12-17 · 正式授权链路的扫码停止提示

[ADR-053](../../adr/ADR-053.md) 的脱敏状态增量。沿用 [AuthSession](../../../openapi.yaml) 和现有扫码状态接口。Collector 保留首次拒绝分类，写入已有 error_code。API 仅在抖音 failed 终态传递可选 failure_code。其他状态、未知内部错误、旧记录或 B 站均省略。前端对缺省及未知值使用原通用提示，不显示后端原始文本。

| 页面证据 | 返回值 | 授权抽屉表现 |
| --- | --- | --- |
| 原有提示检测命中 | SCAN_CHALLENGE | 说明需要本人验证，当前无法在这里操作 |
| 首个拒绝为新增框架 | SCAN_FRAME | 提示未确认的子页面，不推断为官方验证 |
| 二维码请求来源、候选数量、响应或显示核验失败 | SCAN_QR_REJECTED | 提示核验失败且勿使用旧码 |

不改变原有拒绝策略，不自动再次请求登录，不向浏览器发送验证画面。结果从同一条数据库记录读取，失败会话的二维码接口返回 404。只允许固定枚举，正式 API 与 Collector 须同步发布或回退，网页与生成类型一起更新。回滚后允许已有分类留在 error_code，无数据库迁移。未部署、未访问平台，未验证真实验证页、扫码、重启复用、主页及房间绑定、开播或凭证过期重登。

在仓库根目录执行 `M101_JOINT=1 bash scripts/test_m101_db.sh`，临时 PG17 的 9 项凭证测试和 2 项联合测试通过。再用 `M101_JOINT_UI=1 M101_JOINT=1 bash scripts/test_m101_db.sh` 在临时目录构建正式前端，9 项和 2 项均通过，最终权限核验通过。两轮有重复覆盖。断言三个合成页面的分类、失败后无法取图、重启后保留错误分类，新增框架与验证提示共存时保留先触发的框架错误。UI 模式还通过沙箱 Chrome 操作正式平台授权抽屉，三次点击分别看到对应提示且没有二维码。使用独立临时端口及本地合成平台，未写入常用网页构建目录。契约与页面组件各 6 项通过。完整命令见 progress.yaml 的 douyin_scan_stop_reason。

真实接入尚需确认子框架的可信来源及显示范围；保留 ADR-052 的次数边界，前两轮已结束。此次代码不能让用户直接在网页里完成真实安全验证。下一未阻塞项为按正式授权会话审查候选接管契约的身份绑定与失效路径，不把演练接口注册到正式应用。

## 2026-12-17 · 单次真实子文档加载结果

M1-01，用户追加一次抖音登录页只读诊断，0 元，次数已用完。遇验证或未知框架停止，不扫码、不持久化登录态、不部署。登录页请求与本机原库的统计分开记录。本轮不改动正式适配器或出口。

- 原 finintel-demo 七项服务在检查前后均健康。仅聚合读取抖音状态，12 条失败记录中 10 条为 SCAN_PAGE，2 条不能按本次分类确定。无未撤销抖音凭证或已绑定抖音账号。统计在诊断前后未变。现有 Web 静态包未包含 SCAN_FRAME，挂载的扫码源码更新时间晚于运行进程，不能假设线上已加载最新分类。用户提供的主页链接通过 profile_id 与 permitted 本地检查，尚未请求该主页。
- [诊断程序](../../../scripts/m101_qr_diagnostic.py)按子文档请求分别记录来源类别、当前 GET 与路径规则是否允许、响应状态类别、浏览器完成情况。最多八项，不输出地址、请求头、正文、图片、标识或 Cookie。仅在诊断中观察现有事件，未延长等待、放行或修改请求。
- 运行参数沿用本文 20:10 节。无网络且无出口挂载的临时容器先执行 `python /probe/test.py`，17 组合成预检退出 0。只读挂载原 finintel-demo_auth_egress 至 /run/finintel-egress 后**仅一次**执行 `python /probe/test.py --live-once`，退出 2。沙箱检查通过，1 个浏览器、3 个渲染进程，退出时无保留浏览器上下文。
- 主文档 HTTP 200，两次根地址导航，共三个文档请求。首次拒绝为 frame_attached。子框架先挂载和空白导航，随后异源文档请求被判为 denied，未观察到响应，浏览器报告请求失败，再出现非空白导航和移除。没有二维码请求或重绘。该结果补足本次加载失败证据，不能倒推此前每次失败原因。
- 现有规则在框架挂载时已停止授权。异源请求不符合规则与框架挂载拒绝是两个独立事实。没有证据证明它承担验证功能、加载成功后会出码或放行域名即可修复。保持拒绝，不把未知子页转播给本人。
- [官方扫码授权说明](https://developer.open-douyin.com/docs/resource/zh-CN/dop/develop/openapi/account-permission/)使用应用权限、回调地址和临时授权码。[官方登录能力](https://developer.open-douyin.com/docs/resource/zh-CN/dop/ability/opensdk/user-authorization/solution)提供授权用户的应用身份。现有 BrowserAdapter 使用网页会话和站内身份复验。本轮未找到足以证明开放平台授权可按给定第三方主页完成数字 UID、开播及长期房间映射的依据。下一项为核对目标账号能否提供官方应用授权及对应直播查询权限，再决定是否提议独立适配器。
- 本轮诊断文件 SHA-256 为 `d0b588d7bd587504cb0305ab13608a977b81098c6632052b19dc31e22b254600`。默认 .venv 类型检查缺 Playwright，改用锁定 browser 依赖通过。无迁移或运行服务回滚，撤回新增的诊断字段即可恢复旧输出。

## 2026-12-17 · 仅根地址的出码候选版

用户明确只在抖音首页出码。打开授权抽屉不访问首页，点击抖音「扫码授权」才进入原有的扫码会话。主页面精确限定为 https://www.douyin.com/ ，不新增出口路径。没有弹窗时检查可见登录按钮，点击前再检查验证提示。页面出现安全验证与登录状态无关。本轮补充滑块提示识别，真实验证区域尚未接入，发现提示仍撤码并停止。

[扫码适配器](../../../backend/src/finintel/auth/douyin_scan.py)按 [ADR-053](../../adr/ADR-053.md) 等待受限出口已拒绝且失败的单个临时子框架自行移除。不允许成功加载的子页面参与扫码。上次真实事件顺序可在合成页面重现并继续出码。不能据此推断真实页面会随后调用二维码接口。子页移除与出码若并发，仍有可能按先到的出码请求停止。

### 本机候选验证

- 仓库根目录执行 `bash scripts/test_m101_qr_offline.sh`，断网容器沙箱预检和 25 个合成用例通过。包括根地址登录按钮、登录按钮与滑块并存时禁止点击、临时子框架移除、持续存在、重复挂载和过早出码。
- backend 目录执行 `.venv/bin/pytest -q tests/test_auth_gateway.py tests/test_auth_egress.py`，40 项。使用 `uv run --offline --isolated --frozen --extra browser python` 分别执行 `../scripts/m101_scan_occlusion.py` 和 `../scripts/m101_platform_browser.py`，13 项遮挡与撤图用例及双平台合成回归。旧测试原先匹配中文异常，已更新为断言固定的 ScanBlocked 错误码。
- backend 目录执行 `MYPYPATH=tests:tests/integration:../scripts uv run --offline --isolated --frozen --extra browser mypy src/finintel/auth/douyin_scan.py ../scripts/m101_{joint,platform_browser,scan_occlusion,qr_diagnostic}.py`，相同五个文件执行 Ruff check 与 format --check。
- apps/web 目录执行 `pnpm exec vitest run src/components/AuthorizationActions.test.tsx` 通过 7 项，`pnpm run build --outDir /private/tmp/finintel-m101-qr.ahTjoH` 产出独立候选网页，存在打包大小警告。未改线上静态目录。
- 根目录执行 `docker compose -p finintel-demo --env-file .env.example -f compose.yaml -f deploy/auth.compose.yaml -f deploy/auth-local.compose.yaml config --quiet`，仅校验配置。以上最终命令均退出 0。

### 真实验证与回退

下一步按[受控部署说明](controlled-deployment.md)核对当前活动会话和服务版本。原开发配置只读挂载工作区，需同步核对 API、Collector 和 Web，避免把其它未发布修改带入。重启 Collector 会复验已有平台凭证。用户在本机 8080 打开平台授权并点击抖音扫码授权，以出现本次官方二维码为本轮验收点。若遇安全验证、未知页面或码源不匹配，记录界面失败类别，不能把真实验证判定通过。无需传递截图、验证码或 Cookie。无数据库迁移。回退时一并恢复前一版服务源码和静态产物，保留原授权和数据库。

### 2026-12-17 本机部署结果

用户要求转到实际授权验证。部署前未过期的待扫码或已扫码会话为 0。已确认 API 和 Collector 只读挂载当前工作区，重启会加载工作区已有改动。执行 `docker restart --time 12 finintel-demo-collector-1 finintel-demo-api-1` 退出 0。先备份原网页到本机临时目录 `/private/tmp/finintel-8080-before-qr.a5ooxr/dist`，再向 apps/web/dist 复制新 JS 和 CSS，最后原子替换 index.html。保留旧静态文件。未迁移正式数据库，未重建出口或变更监听范围。

8080 返回 index-CdKDGspQ.js，健康检查成功，七项服务 healthy。通过 localhost 回环地址读取 /api/v1/session 和 /api/v1/credentials，均为 HTTP 200。B站有效，抖音缺少授权且需要扫码。未代用户扫码。用户实际看到本轮二维码和授权成功分别验收。若需回退，原网页入口在上述备份内，后端需协调恢复之前版本并重启，不能靠静态回退撤销后端变化。

联合测试首次发现有明确验证提示与未知子框架并存时以验证提示为准。已分别测试两者并存和只有未知子框架两种情况。最终 `M101_JOINT_UI=1 M101_JOINT=1 bash scripts/test_m101_db.sh` 退出 0，临时库 9 项与浏览器联合 2 项通过。

### 本机首页本人操作通道更新

本次替代上文遇提示即停止的处理。正式 BrowserAdapter 通过受限出口创建抖音扫码会话时，将已有操作租约交给 DouyinScan。识别到根文档安全验证且尚未发出二维码请求时，等待最多 8 秒定位有控件的验证区。只在原页面接受本人手势。松开时收回输入，原页面若仍显示验证则再核验，若出现二维码则按原有首方校验出码。无有效租约、验证控件缺失、未知子框架或来源不明时不展示。真实站点的资源及表单请求仍可能被受限出口拒绝，当前并未开放任意资源或 POST。未扩展其他抖音操作。

- 在 backend 下执行 `uv run --offline --isolated --frozen --extra browser python ../scripts/m101_manual_resume.py`，合成控件、手势、原页出码和撤图检查退出 0。同目录执行 `MYPYPATH=../scripts uv run --offline --isolated --frozen --extra browser mypy src/finintel/auth/{douyin_manual,douyin_scan,browser,handoff}.py ../scripts/m101_manual_resume.py`，修正测试中类型收窄后退出 0。上述五个文件 Ruff check 和 format --check 退出 0。
- 在 apps/web 下执行 `pnpm run api:generate`、`pnpm exec eslint src/components/ManualArea.tsx src/components/AuthorizationActions.tsx` 和 `pnpm run build --outDir /private/tmp/finintel-manual-web.4C7QKV` 均退出 0。保留已有包体大小警告。
- 部署前活动扫码数 0。执行 `docker restart --timeout 12 finintel-demo-collector-1 finintel-demo-api-1` 退出 0。网页备份在本机临时目录 /private/tmp/finintel-8080-before-manual.ohEAiD/dist，已先复制静态资源再原子替换入口。七项服务健康。8080 首页、新版 index-BlCwi_Xo.js、session 和 credentials 均返回 200，B站 valid，抖音 missing。无数据库迁移，回退需协调恢复网页和后端并重启。等待用户本人真实验证，保留阻塞状态。

## 5100、5202 与本人提交部署

在本机 8080 通过授权抽屉发起两次真实加载，均于本人验证区停止并取消。仅首个读取端点放行后，原 5100 变为 5202 图片加载失败，新增 image 来源拒绝。第二次限制到原会话的验证响应明确引用的图片后，真实拼图及滑块正常显示，未再记录图片失败。仍有非必要性尚未确定的脚本和其它请求被拒绝，未批量放行。两次均使用本机临时脚本以 Chrome 打开 8080，未拖动验证、扫码、保存登录态或执行付费操作。截图仅用于用户要求的页面核验，不入库、不写仓库。

最后部署的是本人松手后限时一次的原生提交路径，尚未由本人实际提交。没有证据证明真实请求的方法、路径和正文符合候选限制或验证后可正常出码。部署后出口与 Collector 均健康，8080 会话与授权状态接口 200，B站有效，抖音未授权。只读加载与后续提交分别验收。

backend 中执行 `.venv/bin/pytest -q tests/test_auth_gateway.py tests/test_auth_egress.py` 43 项通过。对 auth 下 browser、egress、gateway、douyin_scan、challenge_images、douyin_manual、handoff 七文件执行 Ruff 检查及 `uv run --offline --isolated --frozen --extra browser mypy` 均退出 0。每次本机部署前确认无活动扫码，执行 `docker restart --timeout 12 finintel-demo-auth-egress-1 && docker restart --timeout 12 finintel-demo-collector-1` 退出 0。无数据库迁移。回退需先还原 Collector 再还原出口，保留现有账号数据。
