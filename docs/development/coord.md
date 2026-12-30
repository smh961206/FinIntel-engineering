# COORD-P1 本机多对话开发协作

2026-12-30。用户授权第一阶段。目标是在同一 Git 仓库内阻止重复认领、交叉写入和并发重负载，保留在途工作与录制。独立于产品 73 项，沿用[交付纪律](delivery-plan.md)和[工程约束](../../AGENTS.md)。不改变 M0-07 或 M1 验收。

## 定案前调查

2026-12-30 在 GitHub 搜索 `filelock in:name language:Python` 和 `diskcache in:name language:Python`。分别核对进程互斥及事务限额。采用可复查的版本标签，仅借鉴设计，未安装、执行或复制上游代码。

| 候选 | 竞争、异常退出和等待 | 取舍及维护证据 |
|---|---|---|
| tox-dev/filelock 3.18.0 [Unix 实现](https://github.com/tox-dev/filelock/blob/3.18.0/src/filelock/_unix.py) · [非阻塞与超时测试](https://github.com/tox-dev/filelock/blob/3.18.0/tests/test_filelock.py) | 在同一路径用非阻塞 flock，释放时保留文件，内核在最后一个描述符关闭后释放。单锁不表达任务归属和排队顺序。 | [发布记录](https://github.com/tox-dev/filelock/releases)有后续并发修复。借鉴锁生命周期，限本机 POSIX，无需引入跨平台包。 |
| grantjenks/python-diskcache v5.6.3 [事务](https://github.com/grantjenks/python-diskcache/blob/v5.6.3/diskcache/core.py) · [有界信号量](https://github.com/grantjenks/python-diskcache/blob/v5.6.3/diskcache/recipes.py) · [阻塞测试](https://github.com/grantjenks/python-diskcache/blob/v5.6.3/tests/test_recipes.py) | SQLite 立即写事务内检查并扣减余量，轮询等空位。计数器本身不能确认进程退出，过期也不能证明长任务停止。 | [维护记录](https://github.com/grantjenks/python-diskcache/pulls)可见并发与权限相关提案，未核实后续发版或修复合入情况。只借鉴短事务，不引入缓存、淘汰和序列化依赖。 |
| 本地 | [发布锁](R1.md#并行开发与本轮交付核对)只覆盖配套发布工具。task_context.py 能查任务依赖和历史验收，不能原子认领。独立 Git 工作树不限制重负载。 | 保留以上入口。新增标准库开发脚本，独立状态目录，无后台服务，无业务库迁移，不覆盖已有工作树。 |

新对话使用[本机开工检查、未登记改动提示及开发看板](coord-local.md)，下文保留基础认领协议。

## 对话实际操作

已启用 [P2 验收、集成与交接](coord-p2.md)。新任务以 P2 的 submit、regress、integrate 和发布核对规则为准，以下独立 merge 命令入口只描述旧版。

[ADR-337](../adr/ADR-337.md) 适用同一 Mac、本机文件系统、普通主仓库及其 Git 工作树。用 Python 3.12 标准库。在主目录一次性执行 `python3 -B scripts/coord.py init`，启用后不再执行。状态位于主工作区的 `.finintel-coord/`，已排除 Git 与 Docker 上下文。禁止复制、删除或重建运行中的状态。不同仓库、不同主机之间没有互斥。不要在其他副本自行初始化。

### 开工

1. 在 master 主工作区查看 `git status -sb`、暂存区、最近提交、`git worktree list` 和 `python3 -B scripts/coord.py status`。通过 [task_context.py](../../scripts/task_context.py) 对照原任务、验收与合入证据。先核查未登记的遗留任务和正在运行的资源，不能从空表推断无人工作。旧任务保留现场，满足条件时按[原地接入](coord-local.md#活跃对话与原地登记)办理。
2. 一项可独立交付的工作用稳定的子任务编号和明确目标。下例只示范语法。先判断验收、语义和依赖是否重叠。工具对编号、去标点和空白后的目标、已给出的相同根因、文件或目录的双向包含关系判重。路径按大小写不敏感、Unicode NFC 比较。换一种措辞的同义需求须结合现有记录判断。禁止靠换名称重复开工。不要在参数中登记凭据、私密数据或长日志。
3. `check` 可省略，结果不保留名额。`claim` 会重新检查并原子登记，以当时主线提交为基线输出新独立目录、分支和代次。Codex 自动使用 CODEX_THREAD_ID，缺失时为每个对话指定稳定且唯一的 COORD_OWNER。认领涉及写入 Git 元数据，受限时按仓库权限申请。若已登记但 Git 未成功，用同一对话在主目录核对后执行 `resume <ID>` 补建，不重复认领。
4. 仅在分配的工作树修改。外置解释器和工具用绝对路径，不复制凭据、运行卷或其他对话的未提交文件。共享进度表等文件等到汇总时再申请。公共路径占用时先协调，范围新增失败不影响原认领。

```sh
python3 -B scripts/coord.py status
python3 -B scripts/coord.py check M1-03-A --goal '核对缺片补偿' --issue audio-gap --write backend/tests/test_example.py
python3 -B scripts/coord.py claim M1-03-A --goal '核对缺片补偿' --issue audio-gap --write backend/tests/test_example.py
# 切到输出的工作树根目录，按需扩大写入范围
python3 -B scripts/coord.py extend --write docs/development/progress.yaml
python3 -B scripts/coord.py verify
python3 -B scripts/coord.py run --resource unit --wait 60 -- python3 -m pytest -q backend/tests/test_example.py
```

### 资源和收尾

| 类别 | 同时上限 | 使用条件 |
|---|---:|---|
| unit | 2 | 定向小范围单测，限制工具内部并发 |
| backend-test、web-test、build、docker、browser、postgres、media、heavy | 合计 1 | 全量或高负载前台命令，无法分类时选 heavy |
| merge、deploy | 各 1 | 分别串行主线集成和发布入口。构建、重负载验证要先单独排队。发布仍须原发布锁 |

- 同一任务一次只能申请一个名额。同池按队号先后放行，等待默认 120 秒，0 表示只尝试一次，最大 3600 秒。超时退出，不在后台启动。status 每行是一项登记，updated 为 Unix 秒。ticket 为空表示空闲，有队号时 running 为 0 表示等待，1 表示已获配。退出码 0 表示成功，协调拒绝或用法错误返回 2，子命令沿用自身退出码，结合标准错误判断。
- 只包装已经获准、会等待自身工作完成的前台命令。禁止后台化、嵌套调用和借包装提权。包装进程与直接子进程共同持有锁，下一次协调操作回收已释放的名额。关闭继承描述符或自行脱离的后代、外部 Docker 作业等需要另查实际状态。遇异常保留现场，不强杀。没有实时测量 CPU、内存或未接入进程。
- 调度不会替你做录制门禁。可能影响录制的操作先按 [AGENTS.md](../../AGENTS.md) 评估并检查。排队后在执行入口重查。合入或发布由获授权的负责人在认领树内通过 run 调用既有流程，明确指向正确主线或目标，核对最新基线。直接 Git、Compose 及编辑器没有强制拦截。无安全入口或检查不明则停止对应操作。
- 提交、合入与发布前在任务树执行 `python3 -B scripts/coord.py verify`。检查相对基线的提交结果、暂存、当前文件及未忽略的新文件。分支、对话、路径须匹配。禁止在任务树混入别人的合并结果。结果交接后以 `python3 -B scripts/coord.py release` 结束认领。要求无活动命令、未越界且工作区干净。`release` 仅解除认领。已合入 master 的分支必须按[收尾规则](coord-p2.md#合入后删除分支)删除，目录默认保留。已交付内容仍查 Git 和进度表。
- 任务归属保留至显式释放。若原对话失联，先核对命令、进程、分支、工作树、暂存及未提交文件，确认已停止且允许交接，才由接手对话从主目录执行 `python3 -B scripts/coord.py recover <ID> --confirm-stopped <status显示的原代次>`。有活动命令或代次改变会拒绝。原对话不能继续用原身份运行工具，不会覆盖现场。未确认时等待，禁止按时间自动解除。
- 状态缺失或损坏时停止新写入、合入及发布，不自动重置。回退时先停止派发并核对队列、原任务和未提交内容，待安全交接后回退本次工具和规则，保留状态与工作树。无业务迁移或服务切换。

## 隔离验证

2026-12-30 使用主仓库虚拟环境的绝对路径，在独立工作树执行。测试仅创建一次性 Git 仓库和 Python 子进程。未连接业务数据库、平台、Docker 或真实录制。未验证跨主机、未接入命令、自动唤醒或真实多对话长期负载。

- `python -B -m pytest -q scripts/test_coord.py` 退出 0，8 项通过。覆盖同时认领、跨树查询、目标与共因、目录与越界、接管和失效代次、跨类型重负载排队、子进程持锁、状态丢失、轻量并发上限、等待者中断、Git 建树失败补建及嵌套拒绝。
- `ruff check --config backend/pyproject.toml scripts/coord.py scripts/test_coord.py` 和 `mypy --config-file backend/pyproject.toml scripts/coord.py scripts/test_coord.py` 退出 0。
- `PYTHONPATH=backend/src:scripts python -B -m pytest -q scripts/test_task_context.py scripts/test_ui_docs.py scripts/test_adr_relations.py` 退出 0，23 项通过。`python -B scripts/check_task_consistency.py --current` 覆盖 73 项任务。`python -B scripts/validate_final_design.py` 静态校验通过。
