# M1-01 · 抖音本人操作窗口离线原型

2026-12-17，依据 [ADR-049](../../adr/ADR-049.md) 及用户继续离线原型的指示。范围限独立脚本，原 ADR-040、041 的授权边界不变。关联 AT-018、UI-007、UI-035，只提供局部实验依据。

## 使用方法

在 macOS 当前登录用户的私有临时目录环境中，使用已安装的 Chrome 及本机依赖缓存。从仓库根目录执行以下命令。

```sh
cd backend
uv run --offline --isolated --frozen --extra browser python ../scripts/m101_manual_window.py
```

窗口只展示合成页。按顺序点击「完成模拟验证」「模拟扫码」「完成离线演练」。第二步后占位图应立即消失，第三步之前窗口保持等待。点击取消、关窗或超过 300 秒结束。不要输入任何个人信息。脚本只报告演练结果，退出码 0 也可能是取消或超时。

## 实现与限制

- [原型](../../../scripts/m101_manual_window.py) 使用开启沙箱的独立 Chrome 和临时离线上下文。仅首次主文档允许从内存加载固定 .invalid 地址，无真实平台页面、扫码图、Cookie 导入、截图、数据库或 Collector 连接。页面请求默认拒绝，不提供调试监听端口。临时目录保留无会话内容的互斥锁文件。
- 同一文档内从首次等待进入模拟扫码，再同时设置合成候选标记并隐藏占位图，等待第二次输入。没有读取生产凭据或调用 self。此实验不覆盖真实页面元素遮挡、跨框架识别或正式适配器先检查 Cookie 的竞态。
- 页面忽略脚本直接调用的 click，但浏览器自动化输入也能产生可信事件。文件锁只约束使用相同目录的协作进程。普通 Chrome 窗口仍有地址栏和浏览器快捷键，页面剪贴板限制不覆盖浏览器外壳。未证明本人身份、跨用户和同用户恶意进程隔离、系统级网络封锁或磁盘零留存。禁止将原型改指真实地址。
- 下一步离线验证专用查看器的操作系统级输入与显示隔离、进程中断与过期授权回收。另需在临时库覆盖撤销与提交竞争、重启及复验。以上未完成前不接入授权服务，不扩大出口。真实平台实测仍须另批。

## 检查记录

以下在 backend 执行。[测试脚本](../../../scripts/test_m101_manual_window.py) 初版依赖缺失的 pytest 异步插件，首次 pytest 退出 1，改用标准库 asyncio.run。开发环境未安装 Playwright，浏览器与类型检查使用隔离环境，未新增依赖。

| 命令 | 结果 |
| --- | --- |
| `M101_DEMO_HEADED=1 uv run --offline --isolated --frozen --extra browser pytest -q --tb=short ../scripts/test_m101_manual_window.py` | 退出 0，2 项通过。互斥与释放、同页演练、取消、关窗、弹窗、嵌入框架、POST 拒绝、外部来源、刷新、超时及关闭后输入失效。均为合成输入 |
| `uv run --offline --isolated --frozen --extra browser mypy ../scripts/*manual_window.py` | 退出 0，2 个文件 |
| `.venv/bin/ruff check ../scripts/*manual_window.py` 与 `.venv/bin/ruff format --check ../scripts/*manual_window.py` | 均退出 0 |

另行执行上方使用命令，未注入自动点击，窗口返回「演练结束，未授权」，退出 0。记录为交互路径完成，无法仅凭此结果核实操作者身份。

没有 API、数据库、部署或正式授权逻辑变更。回退时关闭演练窗口，撤回两个独立脚本和相应文档即可。

## 第二轮 · macOS 专用窗口实验

2026-12-17。[启动器](../../../scripts/m101_viewer.py) 将原 HTML 合成页编入临时可执行文件，[原生窗口](../../../scripts/m101_viewer.swift) 用 AppKit 和非持久化 WKWebView 验证窗口控制。仅供本机离线研究。WebKit 与正式 Chromium 不共享会话，未接入 Compose、平台出口或任何账号，不批准替换浏览器引擎。

- 窗口没有地址栏、标签或工具栏。只允许首次主框架加载内存页面，CSP 默认拒绝资源，拒绝后续导航和新窗口。只处理鼠标主键交互，拦截窗口内按键、右键菜单与拖入，Esc 可退出。失焦、关窗、系统会话切换、休眠、内容进程终止或父进程变化时终止，连续时钟限制 300 秒。
- 两版启动器共用私有临时目录的协作锁。原生子进程继承锁描述符，避免父进程退出后窗口尚在时提前释放。锁测试覆盖独立 Python 进程竞争及杀死测试持锁进程后重新获取，未模拟整棵进程树异常退出。
- 普通版本运行时未注入点击，返回「演练结束，未授权」。这只说明本机交互流程结束。自检直接调用窗口事件处理函数，失焦测试通过将窗口移出屏幕触发失焦回调。未测试全局键盘事件、辅助功能注入、录屏、实际休眠或跨用户干预。协作锁不能防范绕开启动器的进程，临时存储不保证系统零留存。

在 backend 下执行。下表中 `uv` 命令使用本机离线缓存。

| 命令 | 退出码及证据 |
| --- | --- |
| `uv run --offline --isolated --frozen --extra browser python ../scripts/m101_viewer.py` | 0，普通窗口完成交互 |
| `uv run --offline --isolated --frozen --extra browser python ../scripts/m101_viewer.py --self-test` | 0，检查窗口配置、快捷键处理、合成点击拒绝、刷新拒绝 |
| `uv run --offline --isolated --frozen --extra browser python ../scripts/m101_viewer.py --focus-test` | 0，失焦退出 |
| `uv run --offline --isolated --frozen --extra browser pytest -q --tb=short ../scripts/test_m101_manual_window.py` | 0，3 项通过，含原 Chrome 回归及跨进程锁 |
| `uv run --offline --isolated --frozen --extra browser mypy ../scripts/*manual_window.py ../scripts/m101_viewer.py` | 0，3 个 Python 文件 |
| `.venv/bin/ruff check ../scripts/m101_viewer.py ../scripts/*manual_window.py` 和 `.venv/bin/ruff format --check ../scripts/m101_viewer.py ../scripts/*manual_window.py` | 均为 0 |

下一步离线评审如何在原 Chromium 上实现同等窗口限制和操作权隔离。不得把 WKWebView 的交互结果作为 Chromium 登录证据或跨引擎转移 Cookie。无正式逻辑、部署或数据迁移。回退时关闭演练窗口，撤回查看器两文件和协作锁增量即可。

## 第三轮 · Chromium 同页全屏实验

2026-12-17，关联 ADR-049。仅在独立沙箱 Chrome 的非持久化上下文内使用固定合成页面，未连接 Collector，未向平台页面注入脚本。

在本机分别以 `--app=about:blank`、`--kiosk` 启动 Chrome 后新建非持久化上下文。两次探测均退出 0，但新页的窗口状态都是 normal，显示模式为 browser，外高 879、内高 792，未证实隐藏工具栏。两种启动参数均未采用。

[原型](../../../scripts/m101_manual_window.py) 增加可选的 `--fullscreen`。初始隐藏演练面板，仅在用户点击、浏览器允许全屏且当前页有焦点时显示。退出全屏、失焦、隐藏、出现额外页面或收到指定组合键时终止。保留原来的超时、来源及请求限制。默认 Chrome 演练和原生窗口不启用此模式。

[测试](../../../scripts/test_m101_manual_window.py) 在进入全屏前写入合成 sessionStorage 标记，二次验证时核对同一页、上下文、标记及旧占位图隐藏。覆盖完成、退出全屏、额外窗口、组合键、合成失焦事件和全屏请求拒绝。首次有界面测试退出 1，拒绝场景的替身错误地向测试驱动返回了拒绝的 Promise，改为仅安装替身后重跑。

| 在 backend 目录执行的命令 | 结果 |
| --- | --- |
| `M101_DEMO_HEADED=1 uv run --offline --isolated --frozen --extra browser pytest -q --tb=short ../scripts/test_m101_manual_window.py -k fullscreen` | 退出 0，1 项覆盖 6 个场景，3 项未选中 |
| `uv run --offline --isolated --frozen --extra browser pytest -q --tb=short ../scripts/test_m101_manual_window.py` | 退出 0，无头回归 4 项通过 |
| `uv run --offline --isolated --frozen --extra browser mypy ../scripts/*manual_window.py ../scripts/m101_viewer.py` | 退出 0，3 个文件 |
| `.venv/bin/ruff check ../scripts/*manual_window.py` | 退出 0 |

**接入结论仍为阻塞。** 当前全屏依赖合成页自身配合。页面级监听无法证明系统快捷键、恶意进程或录屏被阻止，也不能据此认定官方页能在同一限制下运行。合成标记不证明登录复验成功。下一步离线测试由浏览器外部观察窗口状态和撤销交互，使用不含控制脚本的合成目标页，验证页面切换后仍能终止。不得据此启用真实验证。无 API、部署或数据库迁移，回退只需撤回可选模式和对应测试。

另在 backend 执行 `uv run --offline --isolated --frozen --extra browser python ../scripts/m101_manual_window.py --fullscreen`，退出 0，返回「演练结束，未授权」。本次未注入自动点击，操作者身份无法仅凭结果确认。`.venv/bin/ruff format --check ../scripts/*manual_window.py` 退出 0。

## 第四轮 · 无脚本页面的外部窗口控制

2026-12-17，M1-01，仅 macOS 本机合成实验。[控制器](../../../scripts/m101_external_window.py) 在独立沙箱 Chrome 中创建非持久化上下文，禁用页面 JavaScript、下载和 Service Worker，仅从内存按顺序供给四份 .invalid 主文档。没有外部 URL 参数、平台请求、画面转发、Cookie 导入或对外调试端口。演练结束仅表示按顺序到达最后一份合成文档。

- 控制器通过 Playwright 私有管道请求窗口全屏，核对窗口编号、全屏状态、视口尺寸、上下文页面数和 macOS 前台进程。首屏前连续检查 10 次，文档之间通过普通链接切换。请求暂停时只检查浏览器层窗口状态、前台进程和导航约束，避免等待尚未交付的文档渲染。独立监控循环每轮检查后等待 100 毫秒，单次常规状态检查超时 2 秒，演练时限 300 秒。
- 中止条件包括不符合顺序的请求、额外页面或框架、前台进程不匹配和退出全屏。取消链接走拒绝路径。未完成时退出 1，关闭上下文和独立浏览器。合成演练通过也不写入授权。
- 初测 pytest 退出 1，导航暂停时查询渲染尺寸超时。调整后复测退出 1，复用浏览器的第二个窗口从全屏退回普通状态，拒绝首屏。改为每次独立启动并连续检查。初版 mypy 退出 1，已修正测试的常量导入。

| 在 backend 目录执行的命令 | 最终结果 |
| --- | --- |
| `uv run --offline --isolated --frozen --extra browser pytest -q --tb=short ../scripts/test_m101_external_window.py` | 退出 0，[1 项测试](../../../scripts/test_m101_external_window.py)覆盖跨页完成、退出全屏、跳步、取消路径及模拟前台进程不匹配，逐项确认页面及上下文关闭 |
| `uv run --offline --isolated --frozen --extra browser mypy ../scripts/*external_window.py` | 退出 0，2 个文件 |
| `.venv/bin/ruff check --fix ../scripts/*external_window.py` | 退出 0 |

**仍不能接入真实验证。** 前台进程检查无法区分同进程的其他原生窗口，尺寸匹配无法证明工具栏从未短暂出现。轮询有间隔，无法排除短时失焦、辅助功能输入或录屏。测试中通过替换预期进程号模拟不匹配，未证明真实系统切换全部场景。离线禁脚本页面不代表官方动态页面可用。正式 Collector 在隔离容器内，不能直接套用宿主机前台进程判断。下一步离线评审容器与本机窗口如何绑定同一会话、控制器中断时如何收回操作权。没有生产代码、部署、数据库或 API 变更，回退时关闭演练、移除本轮独立脚本及记录即可。

另在 backend 下执行 `uv run --offline --isolated --frozen --extra browser python ../scripts/m101_external_window.py`，退出 0，回报「演练结束，未授权」。未注入自动点击，无法仅凭结果认定操作者身份。`.venv/bin/ruff check ../scripts/*external_window.py` 和 `.venv/bin/ruff format --check ../scripts/*external_window.py` 均退出 0。
