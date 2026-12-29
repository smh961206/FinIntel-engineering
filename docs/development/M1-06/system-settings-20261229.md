# 系统设置八个分区 · D15

2026-12-29，开工基线 `9ce0008e`。用户要求按此前确认的[第十五轮](../../product/confirmed/operations.md#第-15-轮-系统管理)重做，简洁、直观。[上次交付](settings-20261229.md)仅实现部分能力。以实际功能核对系统概况能否直接处理异常、配置是否分工、费用是否能分开查询与核对，以及手机和键盘能否操作。原型数据不作为实现依据。开发和隔离验证完成后，经用户授权推送、独立发布本机 API 和 Web，完成[登录后八区验收](#本机发布与登录验收)。

## 开工调研

按[调研规范](../open-source.md)先于本次方案与编码重新检索 GitHub。共同场景为进入设置看待办、找到目标、展开佐证及失败时能安全返回。以下仓库在查询日均未归档，发布标签与所读提交分开检查。未在本机运行其测试。

| GitHub 关键词和项目 | 实现、测试、维护记录 | 适用性 |
|---|---|---|
| home-assistant/frontend · `ha-config-dashboard`、`backup path:test` | [摘要](https://github.com/home-assistant/frontend/blob/7ef5fa5cf3b44464dfed5acd01467c2d3776b203/src/panels/config/dashboard/ha-config-dashboard.ts#L318-L325)、[异常优先](https://github.com/home-assistant/frontend/blob/7ef5fa5cf3b44464dfed5acd01467c2d3776b203/src/panels/config/dashboard/ha-config-dashboard.ts#L418-L447)、[备份判定](https://github.com/home-assistant/frontend/blob/7ef5fa5cf3b44464dfed5acd01467c2d3776b203/src/data/backup.ts#L369-L406)、[空记录与失败测试](https://github.com/home-assistant/frontend/blob/7ef5fa5cf3b44464dfed5acd01467c2d3776b203/test/data/backup.test.ts#L101-L168)。12 月 29 日设备状态报告变更，发行 [20261125.7](https://github.com/home-assistant/frontend/releases/tag/20261125.7) | Lit 与订阅式面板把待处理项和设置导航分离。适合个人系统常态精简、异常直达。没有证据时保持未知，备份成功不证明恢复通过。沿用本地查询缓存，避免另接自动化系统或云备份。 |
| immich-app/immich · `getSessions`、`session path:web/src/routes` | [设备分组](https://github.com/immich-app/immich/blob/9fb8ce76f51f86d7d84e876dc7628e8fc3f00278/web/src/routes/%28user%29/user-settings/DeviceList.svelte#L10-L55)、[取消和确认回归](https://github.com/immich-app/immich/blob/9fb8ce76f51f86d7d84e876dc7628e8fc3f00278/web/src/routes/%28user%29/user-settings/page.spec.ts#L93-L129)。12 月 26 日调整运行环境打包，发行 [v4.0.1](https://github.com/immich-app/immich/releases/tag/v4.0.1) | Svelte 查询把当前会话和其他设备分开，按目标确认退出。可复用交互分界。单用户本机仅展示能核实的会话和范围，不从浏览器特征推算设备列表，也不引入用户管理 SDK。 |
| grafana/grafana · `DataSourceSettings path:public/app/features/datasources` | [凭据状态](https://github.com/grafana/grafana/blob/330edbd864d9951b46e6074608b35a29895c91f4/public/app/features/datasources/api.ts#L156-L188)、[更新](https://github.com/grafana/grafana/blob/330edbd864d9951b46e6074608b35a29895c91f4/public/app/features/datasources/api.ts#L284-L312)、[映射测试](https://github.com/grafana/grafana/blob/330edbd864d9951b46e6074608b35a29895c91f4/public/app/features/datasources/api.test.ts#L230-L267)。12 月 29 日调整 API 列表查询范围，发行 [v13.4.1](https://github.com/grafana/grafana/releases/tag/v13.4.1) | React 面板按供应商区分安全字段与一般参数。采用只显示状态、主动进入编辑的方式，保留本项目版本与身份核验，空值不会删除密钥。无需外接集群或另管凭据。 |

仅借鉴设计，自行实现，不复制第三方代码，不引入依赖或部署服务，许可清单、锁文件与 SBOM 不变。

## 本次范围和核对入口

主责 M1-06，联动 M0-05、M0-08、M1-09、M1-10、M1-12、M1-13 已有能力。用户提前安排这组设置工作。[D15 确认矩阵](../../product/confirmed/operations.md#第-15-轮-系统管理)保留确认时基线，[当前交互](../../design/ui-ux/settings.md)和[路由矩阵](../../design/experience.md)记录本次变化。沿用 ADR-314 和 ADR-326，供应商准入、加密托管、会话权限、任务工作流和数据模型保持现行规则。没有新增第三方依赖或修改队列。

**最短验证路径**　系统设置 → 系统概况 → 一条待办 → 对应分区。需要轮换时去密钥与服务，调整模型参数时去运行配置，核实消费时去用量与费用。桌面二级导航 192px，窄屏只显示当前选择，八区复用同一个标签。底栏保留日常入口。费用页先看日月汇总，单笔调用和待核实费用分开。历史版本、计价和维护规则只在需要时展开。

| 已确认项及验收 | 实现和复核 | 仍待核实或另有前置 |
|---|---|---|
| D15-01～04，UI-003、024、030、031、035、041 | 三分区扩为八分区，原配置状态升级为系统概况。按授权、费用、巡检、空间、备份和配置列待办，复用底栏数据。已生效及只有保存记录的财经凭据收起。旧地址、搜索、焦点返回、异常入口及窄屏共用导航。 | Web 合成身份与真实登录分列。没有可验证的全库可释放合计，不在首页推算。原生 App 留 MOB。 |
| D15-05～08，AT-015、DB-09、AI-12、UI-027、044 | 供应商凭据与运行参数拆开。DeepSeek 共享，A 股明确选一家，港美股只读。详情分列登记、接入、配置、后台加载、历史真实成功及正式验收。轮换前核对影响，沿用身份复核和不回显。不改场景模型、转写和任务的版本权威。 | 本轮没有真实轮换、探测、财经授权或模型调用。服务登记或历史调用不能代替本次版本验收，原场景评测继续按 M1-13、M3-01。 |
| D15-09～12，UI-018、044 | 运行配置按已接入服务列发布和共享加载版本。编辑抽屉保留非敏感草稿、差异、校验、在途提示及历史参数发布。旧参数生成新版本，沿用当前密钥。并发、重试、心跳、租约、媒体保留和备份目标只读。 | 尚无覆盖所有业务的可编辑参数目录。没有独立进程证据时不报全量加载，不开放重启和自动选窗。记录、平台及存储安全边界不变。 |
| D15-13～15，UI-035、043 | 平台页复用扫码抽屉。区分访问身份和监控账号，查看影响、冷却与下次检测，按场读已有直播轮询，按平台读最近 10 条扫码状态。请求明细按需加载，平台不符拒绝展示。 | 尚无逐次外发请求、分片、长连接及积压的完整流水，不能据此认定所有平台能力正常。真实恢复和平台出站验证另按 M1-12 及原依赖。 |
| D15-16～17，UI-029、030、043 | 运行健康分未解除、已解除，关联通知和处理对象。共享 90 秒巡检有效期，超时撤下正常结论。本机自检只刷新本机查询，显示基础组件、连接和运行快照。 | 依赖已接入巡检的业务范围。无作品、知识研究全链路证明，不自动外呼。真实故障与恢复留史未验。 |
| D15-18～20，UI-014、037、041 | 区分日月入账与调用日期。新增按日趋势，沿用按博主、模型、内容、任务和尝试的全范围统计、有效小时及缓存证据。币种、用途分开。待核实页固定未知状态，混入其他状态不显示整组。来源编号不符拒绝定位。保留账单到任务往返、提醒线、价格版本和调整。 | 按预留核对已有请求，不拆算合并结算。未知不记零，不补发。提醒线仅本浏览器网页启用时生效。实扣、未决对账及供应商凭证待核验。 |
| D15-21～24，UI-048 的只读入口 | 录制盘和已登记文件分列。按物理文件去重，在用、固定和长期保留属于子集。复用按场清理预览和诊断，续页失败保留场次。分列备份、恢复及最近成功备份。当前登录和匿名其他会话分开，保留退出当前会话及最近配置变更。 | M5-05 离线与正式前置 M1-05、M2-04、M5-01、M5-02 未过，保持 `not_started`。未做全库时长估算、维护执行、实收核对、异盘自动备份、隔离恢复、设备撤销和离线回执。退出本机会话不撤销平台授权。 |

## 接口、复用和回滚

- `openapi.yaml`、`tests/contracts/api-examples.json` 先行，生成 `apps/web/src/api/schema.ts`。新增的 `GET /system/overview`、`GET /system/access`、`GET /system/platform-history` 位于现有 `/api/v1` 下，复用登录保护及 `no-store`。只投影允许字段。平台和会话不返回身份标识、凭据、原始错误或地址，变更记录不读取审计载荷。
- `backend/src/finintel/system_api.py` 复用只读事务快照，磁盘读取在事务外限时进行。`notice_storage.py` 让告警与页面共用原阈值。只有进入存储空间才请求 `include_media=true`。`ai/service_admin.py`、`ai/service_usage.py` 使用北京时间按调用日期聚合，至多列最近 30 组，合计不受截断影响。无历史重算、数据库迁移或真实环境写入。
- Web 导航和状态沿用 `SettingsPage`、`settingsNavigation`、`closedTabPath`。复用授权面板、通知查询、账单来源、录制诊断和原参数校验；共用服务状态及维护证据。组件测试覆盖底栏、通知、旧地址、失败重试、平台和场次边界。详见 `apps/web/src/pages/settings/SystemSections.test.tsx`、`BillingPage.test.tsx` 及 `apps/web/scripts/test_external_services_browser.py`。
- 发布先按实际版本核对 API，再验证 Web，分别执行门禁。回退先恢复相容的 Web，再回退 API，无需回退数据或轮换已托管的凭据。只回退本次改动，不覆盖并行工作。

## 隔离验收记录

以下为本机离线检查。项目命令使用 Node 22.22.0、pnpm 和仓库锁定的 Python 3.12 环境，开发 Token 数在本环境不可见。未发起业务模型请求。

| 检查 | 结果与证据 |
|---|---|
| 录制保护 | 主工作区 `backend/.venv/bin/python -B scripts/check_live_recovery.py`，12 月 29 日 10:58:41、11:00:26、11:10:13、11:15:45 UTC 退出 0，查询时无受保护对象。只用于安排离线测试，不作为之后的发布放行。 |
| PostgreSQL 17 | `bash scripts/test_m1_pipeline.sh --system-budget` 退出 0，临时库 2 项通过。用合成登录、受保护文件、多重引用、过期扫码及混合备份结果核对权限、最小字段和去重。核对 53 条未决费用按北京时间跨日归属，合计金额保持未知。 |
| 后端 | backend 内 `.venv/bin/ruff check`、`.venv/bin/mypy` 覆盖 5 个源文件和 2 个集成测试，退出 0。`PYTHONPATH=src:tests .venv/bin/python -B -m pytest -q tests/test_notice_storage.py tests/test_session_api.py tests/test_openapi_contract.py tests/test_entrypoint_imports.py` 34 项通过。初次在注册路由时访问了缩减配置，改为读取概况时才取规则，复测通过。 |
| 契约及资料 | `pnpm --dir apps/web docs:sync` 5 项通过，现行一级菜单未变化。`scripts/validate_runtime_contracts.py`、`scripts/test_task_context.py`、`scripts/test_ui_docs.py`、`scripts/test_adr_relations.py` 离线检查及 23 项测试通过。`tests/test_openapi_contract.py`、`tests/test_web_current.py`、`tests/test_entrypoint_imports.py` 20 项通过，运行契约、服务加载及进度快照 71 项通过。命令有重复覆盖，不合计。 |
| Web 静态 | `apps/web` 下 `pnpm typecheck`、`pnpm lint`、`pnpm format:check`、`pnpm api:check`、`pnpm build` 退出 0。构建仍有大于 500 kB 的包体提示。`ruff format --check` 和 `ruff check` 覆盖共用浏览器夹具及受影响脚本。 |
| Web 交互 | `apps/web` 下 `pnpm exec vitest run --maxWorkers=1 --no-file-parallelism` 最终 103 个文件、1606 项通过，退出 0。专项首次加载备份旧地址曾超过默认等待时间，按同类应用测试等候路由内容，保留成功记录、配置目标和空间无数据的业务断言。包含最后补测的 107 项入口、授权及通知回归。模拟 DOM 有媒体方法未实现提示，不作为媒体播放验收。 |
| Chrome | `bash apps/web/scripts/check_ui.sh` 在隔离 Chrome、拦截请求和合成数据下复测 14/14 组通过，退出 0。首轮 12/14，通过共用设置接口夹具修正 `read_feedback` 的未识别请求，增加磁盘余量断言。`prompts_browser` 曾有末尾查找未滚入视口，原用例未改、重跑通过，原因未证实。最后再对 Web 提交的本地构建运行 `apps/web/scripts/test_external_services_browser.py`，1440×900、768×1024、390×844、320×640 四档通过。覆盖分区切换、遮挡与溢出、Esc、原项还焦、编辑、费用及来源返回。 |
| 截图 | 本机交付的 `finintel-settings-eight/验收截图.md` 列出 44 张原始合成截图，包括八区、备份、调用明细及账单到任务定位，各四档。未放入 Git。可按上列脚本和 `FININTEL_UI_SCREENSHOTS` 重新生成。 |

## 开发阶段交付

- 工作树同步本地主线至 `61bf6041`。API 和类型 `add74d7c`，Web 与交互回归 `13275d32`，资料和验收记录单独提交。按文件核对共 69 个文件，排除临时环境与并行改动。用 `git diff --cached --check` 及暂存树 `git archive` 重建隔离快照运行 `scripts/validate_final_design.py`，核对 334 项确认范围、73 项任务、依赖和链接。
- 此阶段仅完成本地开发和隔离验证，上版三分区的上线记录见原报告及 `3f75b182`。八分区的发布和登录记录如下。

## 本机发布与登录验收

2026-12-29，以下为北京时间。M1-06 主责。远端 `master` 已包含 `add74d7c`、`13275d32`、`088fb3ee`。本机 `finintel-demo` 的设置版本以 `088fb3ee` 为准。无数据库迁移，无消费者切换。

### 部署与录制保护

1. 在 `git archive 088fb3ee` 的 Web 目录运行 `pnpm api:check && pnpm build`，退出 0，保留构建体积提示。实际 API 挂载与主线存在其他差异。按在用清单保留其余文件，仅叠加上文五个 Python 文件及 `openapi.yaml`，断网容器导入应用和费用分组通过。将 `PYTHONPATH` 指向候选包的 `api/src` 与 `backend/tests`，在 `backend` 运行 `.venv/bin/python -B -m pytest -q tests/test_openapi_contract.py tests/test_notice_storage.py tests/test_session_api.py --tb=short`，28 项通过，退出 0。
2. 持本机发布锁逐服务运行 `backend/.venv/bin/python -B scripts/check_live_recovery.py --service api`、`--service web`，准备、切换前和切换后各复查。全平台、全账号均纳入，期间持续有一条抖音直播监控受保护。禁止打断录制器。确认 API 只读挂载媒体和授权目录，Web 不挂载两者。每次仅对一个目标执行 `docker compose -p finintel-demo -f - up -d --no-deps --no-build --pull never --wait --wait-timeout 95 <服务>`，退出 0。
3. 19:42:23 API 切换至 `c1097fac5cde`，容器中 349 个文件及契约摘要匹配。19:42:58 Web 切换至 `23d5cee041c8`，含保留的旧资源共 1838 个文件匹配。17 个路由、51 个当版资源逐项核对 HTTP 响应。三个新增系统查询未登录均返回 401 和 `no-store`。每次独立切换其余八个实例不变。
4. 19:50:27 和 19:51:57 再查两个服务及全栈，九个实例均健康。与发布前相比，七个非目标实例保持一致。录制器 `a28314ac2600` 仍于当天 14:24:03 启动，重启 0 次，网络、挂载、镜像及配置一致。门禁未见未结束直播、录制运行或有效租约。未取得切换期间自然实播的连续媒体样本。

### 已登录的真实页面

19:50 和 19:51 在独立临时 Chrome 运行本机只读检查 `backend/.venv/bin/python -B -u <临时目录>/accept.py` 和告警补查 `notice.py`，均退出 0。无交互登录仅限 `http://127.0.0.1:8080` 的表单，每次只允许一次登录提交和站内只读请求。未替换接口响应、未向平台外呼、未提交业务变更。1440 × 900 和 390 × 844 两个视口都通过八区导航、唯一设置标签、核心内容及溢出检查，共 16 项。详细操作在桌面执行，窄屏另验收起与 Esc 还焦。无脚本错误、接口错误或拦截到的越界请求。

| 分区 | 登录后核对结果 |
|---|---|
| 系统概况 | 两个待办入口分别直达平台授权和运行健康。配置折叠显示 4 项生效、2 项待核实。进入语音转写配置再返回，焦点回到原项。 |
| 密钥与服务 | 三家财经凭据状态可读，A 股单选来源与服务端一致。计费、加载、历史成功和正式验收分列。打开共享密钥抽屉，输入为空，Esc 返回原按钮。当前 A 股来源与港美股凭据均已有保存记录，暂无后台加载证据。 |
| 运行配置 | ASR、Flash、Pro 的发布版本均与后台共享加载记录一致。可展开本机运行规则、查看价格版本并关闭抽屉。未逐进程核对。 |
| 平台授权 | 两个平台分别查监控、扫码历史和按平台筛选的场次，历史只返回状态与时间。B 站本机记录有效，抖音待本人验证。未扫码、未探测或重新授权。 |
| 运行健康 | 本机自检刷新健康、快照、通知健康及列表四项查询。未解除与已解除可切换。概况计数与三条未解除记录一致。两条录像与转写音频范围不一致首次出现于 14:23，一条本人验证首次出现于 19:36，均早于 API 切换。保留原告警，未标已读或解除。 |
| 用量与费用 | 日月汇总、金额精度切换、按日趋势 14 组且未截断、调用明细和单笔计价抽屉通过。待核实筛选返回空集。未发起真实收费或供应商对账。 |
| 存储与备份 | 录制盘压力正常，用量条与接口一致。媒体分类合计与总量一致，保护量未超过总量。展开保留规则和清理预览后停在选场。可查看备份目标，当时暂无成功备份或恢复任务记录。 |
| 安全与设备 | 当前密码登录、访问范围、匿名活动条数及配置变更可核对。未退出或撤销其他会话。 |

验收原始汇总仅留本机 `data/releases/settings-d15-088fb3ee/` 下的 `api.verified.json`、`web.verified.json`、`authenticated-verified.json`。另存桌面与窄屏共 10 张首屏截图，遮挡账号，跳过身份、通知和会话页面。仓库不存截图、凭据、会话或逐笔金额。

**回退和后续**　保留 `settings-main-7df1721e` 在用旧包和逐服务回退清单。需要回退时重新持锁核实当时运行基线和门禁，依次独立恢复 Web、API。下一项可直接复核两条既有告警对应的回放，确认末尾是否含讲话。抖音平台验证需要本人完成，相关监控恢复另验。逐进程加载、供应商实账、真实写入、维护和原生 App 仍按各自任务验收，M5-05 保持 `not_started`。
