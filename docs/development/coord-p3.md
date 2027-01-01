# COORD-P3 · 派单与证据

## 2027-01-01 前置调研

在 GitHub 检索 `huey in:name org:coleifer archived:false` 和 `sqlalchemy in:name org:sqlalchemy archived:false`。两者未归档。以下按固定版本核对发布与维护记录，不推断最新版本或维护承诺。比较两种故障：回执提交后丢失响应，两个写者根据旧快照提交。

- Huey 2.5.3 [SQLite 实现](https://github.com/coleifer/huey/blob/2.5.3/huey/storage.py#L817-L826)、[冲突测试](https://github.com/coleifer/huey/blob/2.5.3/huey/tests/test_storage.py#L112-L119)、[发布说明](https://github.com/coleifer/huey/blob/2.5.3/CHANGELOG.md#L8-L16)。利用唯一键拒绝重复插入，保留首次值。适合重试，同键本身不能判断旧快照。已有 P1 前台执行器，不引入后台消费者或队列。
- SQLAlchemy 2.0.36 [更新行数校验](https://github.com/sqlalchemy/sqlalchemy/blob/rel_2_0_36/lib/sqlalchemy/orm/persistence.py#L946-L957)、[双会话测试](https://github.com/sqlalchemy/sqlalchemy/blob/rel_2_0_36/test/orm/test_versioning.py#L194-L224)、[发布修复](https://github.com/sqlalchemy/sqlalchemy/blob/rel_2_0_36/doc/build/changelog/changelog_20.rst#L11-L24)。旧版本写入必须失败，避免最后提交覆盖已确认修改。单靠冲突异常无法识别响应丢失后的同一请求。协调脚本沿用标准库，不引入 ORM 或业务数据库连接。
- 本地 coord.py 已有单库、BEGIN IMMEDIATE、工作树独占和 P2 版本证据。复用这些边界，将操作内容与操作者摘要作为唯一重试键，在事务中比较相关版本。只借鉴设计，不复制代码、引入依赖或修改供应链清单。

### 角色迁移补充调研

GitHub 检索 `cpython in:name org:python archived:false` 和 `django in:name org:django archived:false`，两者均未归档。核对 CPython 3.12.8 的 [文件打开约束](https://github.com/python/cpython/blob/v3.12.8/Lib/tempfile.py#L52-L54)、[私有模式测试](https://github.com/python/cpython/blob/v3.12.8/Lib/test/test_tempfile.py#L446-L457)及[维护记录](https://github.com/python/cpython/blob/v3.12.8/Misc/NEWS.d/3.12.8.rst#L90-L96)，Django 5.1.4 的 [路径边界](https://github.com/django/django/blob/5.1.4/django/utils/_os.py#L9-L34)、[越界测试](https://github.com/django/django/blob/5.1.4/tests/utils_tests/test_os_utils.py#L26-L29)及[安全修复记录](https://github.com/django/django/blob/5.1.4/docs/releases/5.1.4.txt)。文件权限不能判断实际项目，路径规范化不能识别凭据来源。沿用本机主目录检查，结合规范路径、主机指纹、受控文件描述符和逐操作交接引用。只参考设计，不复制或增依赖。

## P3-01 范围与启停

只涉及 FinIntel 和 HomeServer-Deployment。用户作决策，汇总入口按需转交和汇报。Mac 总工程师是唯一派单及验收者。home-dev 负责应用，Windows 负责运维。专项执行方、汇总入口和进度写者均可按核准交接重绑。原 P1 认领、P2、CI3/5、实际审批、录制与费用保护、HS-13 和 worker.lock 全部继续生效。

本轮仅隔离候选。下文为另行获批后的使用说明，不代表已启用。所有 P3 命令从唯一主目录调用主工程解释器与 scripts/coord.py，使用当前对话原身份。不得指向旧副本、手工改表或共享私人标识。

1. 最早窗口在候选经总工程师复核、获准按 P2 合入、同版完整 CI 通过、原负责人清理、CI5 同版公开确认和 TEST 核销之后。先核对主机、primary-home-dev、主线与调度库版本，确认无 P1 占用、job、P2 队列和 pending 发布。暂停新开工，所有入口统一主脚本，确认授权及全账号保护。通过 SQLite 在线备份生成私有副本，在隔离目录核验完整性、表与记录数、可恢复性，保留原版本。禁止混用旧脚本。
2. Mac 只保留 intake 和 lead，旧本地专项由原身份收尾。新执行方只在对应远端项目新建。由总工程师通过已配对控制面核实实际主机、项目绝对路径、对话原身份与明确接收，去重后独立配置下面的本机信任文件。无核实通道时停止启用。禁止执行方自行签发。先在临时副本对照预期角色、拒绝路径和回退结果。
3. 获准后由已核实的 home-dev 转交者按总工程师本次引用执行 `p3 upgrade --confirm upgrade --relay <引用>`。启停在原 worker.lock、主线串行锁和 SQLite 写事务内复查空闲、CI3 及 home-dev 同版完整 CI，争用即退出。只新增 p3_meta 和 p3_log，独立版本 1，保留 user_version 和旧表。普通开工和看板不建表。核对 `p3 show` 的 bindings、history 和 P1/P2 账目后再恢复开工。
4. 回退同样先获准、备份、空闲，完成冻结批次或撤队取消。用本次引用执行 `p3 rollback --confirm rollback --relay <引用>`，停用保留附表及历史，show 返回空对象，P1/P2 继续。恢复前确认进度文件无漂移、角色未失效，按新代次重新授权启用。异常时停止并保留原库及备份，禁止原地覆盖还原或自行重置基线。

### 身份与转交

- 私有目录下的 `.finintel-coord/p3-trust.json` 由受控交接方独立维护，当前用户独占 0600 普通单链接文件，最多 64 KiB，拒绝符号链接和重复键。只保存脱敏引用，严禁提交。sites 包含 home、mac、windows 三个不同的主机与项目联合摘要。home 由本机 machine-id、空字节与实际主目录规范路径拼接取 SHA-256，远端值由配对方在实际目标独立核验。home-dev 的 `p3 identity` 只输出对话摘要、站点摘要和启停代次 epoch。
- members 以对话 ID 的 SHA-256 为唯一键，值仅含 role、endpoint、confirmation。后两项为站点摘要和已确认接收记录的摘要。lead、intake 限 mac，app 限 home，ops 限 windows。initial 指明首任 lead、intake、summary 三个对话摘要，summary 由 app 担任。换人保留旧记录，bind 与 rebind 新身份均须预先核实。history 可查初始和历次绑定，按对话去重，同单重派和重复接单拒绝。
- 本机只接受原生 CODEX_THREAD_ID 对应的 app，拒绝 COORD_OWNER 替代。跨端使用 `--relay`，由已核验的本机 app 转交，relay 映射由配对控制面预置，键是 reference 函数生成的请求摘要，值为远端对话摘要。绑定双方完整成员记录、epoch、除 relay 以外的信任文件摘要及请求对象，按脚本 envelope 和 reference 的排序紧凑 JSON 编码。启停请求是 op 与完整 head，七键导入补 op=windows。只由核验方在核对本次请求后登记，失效即移除。摘要不是签名，同一系统用户可改环境和私有文件，不能抵御该用户恶意篡改。代码不建立跨端信任通道，不存密钥，不自动传输。
- 没有接收方或通道时用 hold 留待送达，恢复后经核实再 rebind、accept，不回退 Mac。P1 新开工和 attach 只允许已接单的本机应用身份。原登记重入沿用同一树，释放后不能复用同一接单建树。extend、recover、submit 也核归属，活动登记不允许 P3 换人。授权与资源原门禁独立。

## P3-02 派单、接单、回执和验收

`p3 record` 从标准输入读一个 UTF-8 无 BOM JSON 对象并等待 EOF，最多 1024 字节。字段严格匹配，不传自由文本、路径、真实日志、账号或凭据。下表各行另带 op，返回 P3 编号。source、proof、scope 和 owner 是 64 位小写十六进制摘要。source 指已脱敏的派工、证据或决定的引用，scope 指核准目标、允许/禁止范围、验收和停止条件的脱敏清单。严禁对原密钥作摘要后提交。拒绝未知字段、重复键和类型不符。只使用公开任务号，禁止把正文编码到任何字段。

| op | 字段 | 条件与作用 |
|---|---|---|
| bind | role, owner, revision, source | lead 对照 roles.revision 绑定 lead、summary 或 intake。进度认领或冻结期间不换汇总人 |
| assign | task, project, owner, depends, scope, source | lead 派发唯一单号。app 或 ops，后者只收 HS 编号。depends 为空字符串或逗号分隔的既有单号，先建前置，拒绝循环 |
| hold | task, project, depends, scope, source | lead 登记待送达，禁止指派本地替身 |
| accept | task, revision, source | 指定执行方接单，区别于阶段报告 |
| rebind | task, revision, owner, source | lead 核实原任务无占用。原接单及未验报告失效，新人重新接单 |
| report | task, revision, stage, result, reason, until, source | 已接单者报告。新报告撤下同阶段旧验收，其他阶段独立 |
| review | task, revision, stage, result, source | lead 逐条核验对应最新报告。通过须报告通过且依赖已通过同阶段，不能推断其他阶段 |

revision 使用 orders 中该单最近 revision，初始为派单编号。各阶段依次可标识为 validation、merge、ci、public、test、production、real，不自动推进。result 为 passed、failed、pending、blocked。reason 为 none、protected、unavailable、missing_sample、failed。until 为 none、sample、dependency、idle、decision、repair、access。通过只用 none，未通过须有原因与解除条件。缺自然样本用 pending、missing_sample、sample。Windows 侧只有外部回执时保留外部证据，不代接单或伪造验收。派单记录与 P1 技术占用分离，跨端没有共享身份时不得冒用本地会话。

## P3-03 授权记录

lead 用 authority 记录 task、scope、stage、revision（限定完整 Git SHA）、status（recorded 或 denied）、expires（未来 UTC 秒）、source。范围须匹配原单。撤销或拒绝用 withdraw 的 ref、status（revoked 或 denied）、source。到期显示 expired。记录仅用于对账，实际审批必须在相应平台针对操作获得。拒绝后停止该操作，禁止将记录作为凭据传入发布工具。

## P3-04 单写汇总

1. 独立任务按专项文档提交报告，不认领进度文件。指定写者另开 P1 汇总任务，精确认领 docs/development/progress.yaml。原检查覆盖父目录、attach、extend 和 recover。P3 不直接编辑跟踪文件。
2. 从 show 取得 pending 的全部回执和 batch 摘要，核对分项内容。标准 P1 工作树中更新实际条目，在文件中独立一行写入 `# COORD-P3 <batch>`。按原流程 verify、提交、validate。入队前由写者在主目录提交 freeze，字段为 task（汇总任务）、revision（summary.id，初始 0）、batch、head（任务提交）、before 和 after（基线及候选的 progress.yaml Git blob）。只改注释不能确认。若到达新记录导致摘要不符，先重新核对。机器校验集合作用域和文件版本，具体描述由总工程师验收。
3. 冻结后按 P2 提交队列、回归、获准合入。submit 检查冻结头。发生变化先按 P2 撤队，再用 cancel 的 ref（冻结编号）、source 解除未合入批次。待办保留，重新提交应使用新版本。
4. summary 带 ref（冻结编号）、delivery（交付号）、merged（合入完整 SHA）。比对原提交、入队者、两个 blob 和当前主线。确认只消费冻结时的回执编号，后来项不受影响。旧批次、重复确认或漂移拒绝。响应丢失先查 show，禁止重发确认。汇总仍走既有授权和交付流程。

## P3-05 Windows 脱敏证据

总工程师人工核对后用 `p3 windows` 从标准输入导入。与 record 入口分离，不带 op。只接受七键。v 为整数 1，task 全匹配 `HS-[0-9]{2}(-[A-Z0-9]{1,12}){0,3}` 且已派到 ops，stage 限 validation、production、real，result 和 reason 沿用上文，只有 passed 使用 none。evidence_sha256 为 64 位小写十六进制，observed_at 为不晚于当前时间的正整数 UTC 秒。拒绝布尔数值。样例见 test_coord_p3.py 的 WINDOW，187 字节，无尾换行，SHA-256 为 `22cba7ed504e2653b3621b126af083182c3da85350f467f843748e744d5cb9b1`。不得据此自动验收、部署或授权。

## P3-06 与 P3-07 看板和待发送事件

原 `board` 手工刷新私有快照。P3 派单、接单、提交证据、待汇总批次和外部证据与 P2 实际记录分别展示。无后台刷新。review 产生阶段交付事件，负责人或 lead 可用 decision、risk 加 task、source 登记待决策或实质风险。事件编号即原日志编号，写入同一事务。重复事件返回原编号。无通道时保持 pending，不自动发送。仅 intake 根据实际结果用 outcome 加 ref、revision（事件最新版本）、state（failed 或 acknowledged）、proof 记录。失败后按相同事件号和新版本恢复，已确认事件不能回退。每次重试前核实外部接收情况，不能由队列状态推断消息已送达。

## 候选证据与待汇总增量

COORD-P3-01～07 在隔离树完成候选，状态为离线验证。共享进度表仍由其他在途任务占用，留此增量待统一汇总。未启用在役库，未配置真实信任文件，未验证真实跨端投递、生产或平台，未授权公开。

- 原脚本 run --resource unit 下执行 `python -B -m pytest -q --tb=short -p no:cacheprovider scripts/test_coord_p3.py`，37 项通过，退出 0。包括重绑与接收、无通道、旧转交及重复开工拒绝、迟到汇总、CI3 待推、失败回滚、Windows 合成样例与看板。临时仓库没有接入真实 CI，实际同版 CI 与资源许可需启用前重新核实。
- 新增两文件 mypy --follow-imports=silent 通过。五个 Python 文件按 backend/pyproject.toml 执行 Ruff check 和 format --check 通过，退出 0。候选全量协作回归以提交后的 P2 validate 证据为准。
