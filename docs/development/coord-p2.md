# COORD-P2 同机测试、集成和交接

2026-12-30 用户授权第二阶段。验收目标是避免重复离线验证，基于当前主线协调集成与发布，断点可追溯且回收不触碰未交付现场。沿用 [P1 操作边界](coord.md)，不把工具任务记作产品 73 项的进度。

## home-dev 增量

[HS-07/08-CI1](HS-07-08-CI1.md) 适用于后续新建 task/*。按原流程 release 后，由 GitHub 收尾工具调用 finish，仅处理本人新建且满足保护条件的任务。新旧目录禁止按分支祖先关系批删。Fake 版本锁、重任务锁和失败阻断见该说明。其他仓库和历史树保持原流程。

[CI2 共享 Fake TEST](HS-07-08-CI2.md#执行和验收) 验收前，负责人在 home-dev 主目录用 `coord test-pin <当前 TEST 完整 SHA>` 锁定版本。验收后由原持有人用 `coord test-unpin <同一完整 SHA>` 解锁。若主线已更新且同版完整 CI 通过，工具自动复核 GitHub 推送记录和切换条件，满足条件后追平主线。

按目标提交的 `revision` 查询主目录 `.finintel-coord/test-events.jsonl` 的最新事件，结合 `coord queue` 和 `coord history` 核对交付。`ready` 表示该版可体验，`pinned` 表示仍保留 `previous` 所示的验收版本，`unknown` 表示恢复结果不明，保留 `pending` 并由负责人核查现场，禁止盲重试。

## 定案前 GitHub 调查

2026-12-30 以 `cache in:name org:actions`、`git in:name org:git`、`merge queue bors` 搜索。选取直接覆盖缓存匹配、合并冲突和安全移除的官方实现，未选择依赖托管平台事件和远端权限的机器人。

| 候选及固定版本 | 关键实现和测试 | 对本机开发的取舍 |
|---|---|---|
| actions/cache v4.2.3 | [恢复入口](https://github.com/actions/cache/blob/v4.2.3/src/restoreImpl.ts) 区分精确命中与回退键。[测试](https://github.com/actions/cache/blob/v4.2.3/__tests__/restoreImpl.test.ts) 分别断言原键与前缀恢复。[发布记录](https://github.com/actions/cache/blob/v4.2.3/RELEASES.md) 含日志脱敏修复。 | 借鉴精确匹配。远端缓存依赖 Actions 运行环境，前缀命中不能证明验收等价。只登记本地摘要和结果，不持久化命令参数、环境值或输出。 |
| git/git v2.47.2 | [合并实现](https://github.com/git/git/blob/v2.47.2/builtin/merge-tree.c) 和[冲突测试](https://github.com/git/git/blob/v2.47.2/t/t4301-merge-tree-write-tree.sh) 表明冲突也可能输出树，须先检查退出码。[工作树实现](https://github.com/git/git/blob/v2.47.2/builtin/worktree.c) 及[测试](https://github.com/git/git/blob/v2.47.2/t/t2403-worktree-move.sh) 涵盖锁、脏文件、未跟踪与子模块。[版本记录](https://github.com/git/git/blob/v2.47.2/Documentation/RelNotes/2.47.2.txt) 包含维护修复。 | 使用已有 Git CLI 在独立目录验证合并内容。原生 remove 不能证明分支已交付，也不保护所有忽略文件，增加登记、交付、身份和目录检查。 |
| 本地 COORD-P1 | SQLite 登记、作业持锁、代次接管及互斥已具备。release 后原记录消失，命令成功没有对应版本和证据。 | 复用队列和现场保护，增量保留独立记录，避免新服务和外部调用。 |

以上是标签级代码阅读，未推断最新版、维护承诺或本机性能。未复制上游代码或新增依赖。

## 使用顺序

在同一 Mac 的主工程和其认领工作树使用。原有对话不补登记，独立克隆不共享。使用工程 Python 3.12，避免工作树的系统解释器版本不同。以下示例中的编号、证据标签和命令按实际任务替换。仅在当前用户授权内操作。

```sh
V=/Users/shenminghui/FinIntel-engineering/backend/.venv/bin/python
"/Users/shenminghui/FinIntel-engineering/backend/.venv/bin" -B scripts/coord.py status
"/Users/shenminghui/FinIntel-engineering/backend/.venv/bin" -B scripts/coord.py queue
"/Users/shenminghui/FinIntel-engineering/backend/.venv/bin" -B scripts/coord.py history COORD-P2
"/Users/shenminghui/FinIntel-engineering/backend/.venv/bin" -B scripts/coord.py evidence COORD-P2
```

### 共享离线证据

1. 沿用 [P1 认领](coord.md)，在独立工作树先 verify、按文件提交。validate 和 regress 只接受干净提交，用临时 Git 索引导出提交内容，在新目录运行测试。命令从快照根目录执行，解释器用绝对路径，依赖使用固定环境。示例为小范围回归，正式使用应覆盖本轮全部强制范围。
2. 指纹包含完整 Git 内容树、用例集、命令、平台、解释器及人工提供的依赖环境、配置和样本版本。变更任何一项都重新运行。环境、配置和样本使用可重现的版本或摘要，无法证明一致时加 `--fresh`。不自动探测外部依赖。避免绝对源码路径、指回旧工作区的环境变量或未经授权的脚本。
3. 只对已授权离线命令复用最新完全匹配的通过记录。每次新执行产生独立 JUnit XML，要求有实际用例、零退出、无跳过或失败、计数一致，且跟踪内容不变。命令参数和报告原文不写库，保留摘要、用例数和结果。中断的 pending、失败和空报告不能复用。无 JUnit 输出的检查继续通过 run 执行并另记证据，不能用假报告替代。真实平台、费用、部署门禁、人工验收不复用。

```sh
"/Users/shenminghui/FinIntel-engineering/backend/.venv/bin" -B scripts/coord.py validate --suite coord --environment py312-lock1 --config offline-v1 --sample tmp-v1 -- "/Users/shenminghui/FinIntel-engineering/backend/.venv/bin" -B -m pytest -q scripts/test_coord_delivery.py '--junitxml={junit}'
```

### 集成与发布

1. 在任务树执行 `submit`，以交付号排队。只有队首可 regress，必须使用同样的四项标签及 JUnit 参数。始终重跑合并树。主线推进后重新 regress。候选提交改变时先 withdraw，再 submit。未完成的队首由原负责人撤回或交接，不抢占。
2. 确认已有对应合入权限，在任务树执行 `integrate --confirm 交付号`。复查主线、工作区、队首和回归结果，使用 Git merge-tree 生成的树及两个父提交创建本地合并提交，以 ff-only 更新 master。冲突、主线漂移、已有跟踪文件修改时停止，不做清理或覆盖。Git 成功但登记前中断时，原样核对两个父提交和树才可补登记。Git 主线合入单独排队，P2 禁止将任意命令作为 run 的 merge 入口。integrate 只更新本地主线，公开推送由审核后的独立收尾步骤执行。
3. CI、隔离 TEST 和真实验收各自核对后从主目录执行 `record 交付号 --revision 完整合入提交 --stage ci|test|accepted --proof 脱敏证据标识`（阶段三选一）。登记仅代表负责人提供了该证据，工具不访问外部系统判断内容。未登记部署不能登记真实验收。
4. 仅已单独获准的发布使用任务树的 `run --resource deploy --delivery 交付号 --target 环境及服务 --baseline 现场版本摘要 -- 已审核发布入口及其参数`。执行前写入 pending，只准最新合入版本。入口须使用 COORD_REVISION、COORD_TARGET、COORD_BASELINE 核查实际目标，不直接发布任务树内容。工具无法代替[发布锁](R1.md#并行开发与本轮交付核对)、逐服务录制门禁、Worker 交接及真实基线比较，入口不能保证这些要求时停止。即便命令失败，也需先核查现场，禁止盲重试。
5. 原负责人在主目录以 record 的相同版本、证据参数和 `--stage deployed --attempt 尝试号` 核销实际切换，确认完全未生效时用 aborted。结果未知保留 pending，阻止下一次发布和该任务释放。已登记的同版本同目标拒绝重复发布。无需发布的开发交付合入后直接 release，保留目录和分支。

### 合入后删除分支

home-dev 开发库只常驻 `master`。所有其他分支合入 `master` 后，负责人必须在本次收尾中删除并报告结果。此规则不涉及 CI 接收库、Mac 保留副本或远程引用。

1. 完成依赖该分支的交付操作。已登记任务先执行 `release`，回到主目录核对 `status`、`history` 和 `git worktree list --porcelain`。确认无其他任务、命令或发布占用，主工作树位于 `master`，待删分支头与已交付提交一致，并用 `git merge-base --is-ancestor <分支头提交> master` 确认已完整合入。
2. 若分支仍在本任务工作树中检出，先核对目录、分支和提交，确认工作树干净、无锁且无在途操作。默认在该树执行 `git switch --detach <原提交>`，核对 HEAD 不变并保留文件。若已另获授权回收目录，先按下节执行 `recycle`，不要提前分离。不得操作他人工作树。
3. 从主目录复查分支头未变且已无工作树检出，执行 `git branch -d -- <分支名>`。核对 `refs/heads/<分支名>` 已不存在且 `master` 未被改动。遇到占用、版本漂移、未合入提交、删除失败或状态不明，停止该分支的操作，记录原因和解除条件，解除后复查并补删。禁止强删或批量清理。

### 交接和回收

- 原负责人在任务树执行 `handoff --done 已完成内容 --next 下一步 --blocker 阻塞说明`。允许保留未提交修改，登记提交、工作区状态和说明，冻结本任务。命令仍在排队或运行时不能交接。接手者从主目录查看 history、status 和 queue，确认原执行者已停止，再执行 `recover 任务ID --confirm-stopped 原代次`。意外失联同样先查现场，未交接的口头上下文不能自动恢复。
- 只回收 P2 队列已合入且 release 的任务树。最后负责人从主目录执行 `recycle 交付号` 预览。在另获删除授权、确认没有外部进程或引用后，加 `--confirm 预览中的完整分支提交` 复查并执行非强制 Git 移除。`recycle` 只移除工作树，随后仍须按上节删除分支。存在锁、忽略或未跟踪文件、改动、特殊索引标志、stash、路径或版本异常均停止。不会自动清理旧树、用户目录、未交付提交或发布挂载。
- 所有登记内容限脱敏工作摘要。P2 首次使用在本机协调库增建表，不重建库，不处理业务数据。旧版命令无法强制执行新规则，P2 任务始终使用新版工具。回退遵循 [ADR-338](../adr/ADR-338.md)。

## 验证记录

- 2026-12-30 独立任务树经 P1 的 unit 队列执行 `python -B -m pytest -qx scripts/test_coord_delivery.py`，7 项通过，退出 0。覆盖跨工作树命中、输入漂移、报告与失败失效、合并冲突及重验、顺序交付、脏现场交接、发布待核对和安全回收。在一次性 Git 仓库使用夹具，未上线、未处理任何真实业务或既有工作树。
- 合并候选的实际版本和集中回归结果以 `queue COORD-P2` 和 `evidence COORD-P2` 为准。长期多对话并发、外部 CI、真实发布与实机人工验收未在本轮执行。
