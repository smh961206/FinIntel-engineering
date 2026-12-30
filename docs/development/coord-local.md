# COORD-LOCAL 新对话开工、未登记改动与本机看板

## 定案前调查

2026-12-30 检索 GitHub 的 `codex in:name org:openai`、`git in:name org:git` 和 `worktree status dashboard cli`。目标是在授权内减少人工提醒，发现遗留工作树写入迹象，并从本机查看当前工作。优先核实事件及状态来源，未采用只按分支名推测对话活动的方案。

| 候选和依据 | 适用性与取舍 |
|---|---|
| openai/codex [SessionStart 实现和内联测试](https://github.com/openai/codex/blob/cfbdbdcc4a6308425c91e70d30fca332f1bdd530/codex-rs/hooks/src/events/session_start.rs) · [官方事件和审核说明](https://developers.openai.com/codex/hooks/) · [信任相关问题](https://github.com/openai/codex/issues/46210) | 成功输出进入模型上下文。只提供固定指令及计数，避免注入任务描述、路径和用户消息。仅在审核后对新会话触发。不能由启动事件判断未来写入范围。实查本机 CLI 0.180.0 的 hooks 已启用，桌面端是否完成审核须另验。 |
| git/git v2.47.2 [工作树清单](https://github.com/git/git/blob/v2.47.2/builtin/worktree.c) · [分隔和缺失状态测试](https://github.com/git/git/blob/v2.47.2/t/t2402-worktree-list.sh) · [维护记录](https://github.com/git/git/blob/v2.47.2/Documentation/RelNotes/2.47.2.txt) | 使用已有 Git 的 NUL 分隔清单，区分独立、锁定、分离和失效目录。仅检查修改迹象，不能证明有人在线。禁用可选索引写入，限制时间，不清理。 |
| 本地 [P1](coord.md)、[P2](coord-p2.md) | 已有认领事务、队列和证据。新增统一只读视图、开工提示及文件冲突预警。沿用同一数据库和命令入口，不把临时状态放进业务站点。 |

只借鉴设计，未复制第三方源码或增加依赖。标签及项目源码不代表本机客户端当前信任状态。

## 日常使用

在本机 FinIntel 工程直接提出开发需求即可。用户无需提供编号或操作 Git。Codex 从主工作区核对任务、授权、验收和写入范围，使用以下入口。命令示例里的任务和路径仅供说明。

```sh
V=/Users/shenminghui/FinIntel-engineering/backend/.venv/bin/python
"/Users/shenminghui/FinIntel-engineering/backend/.venv/bin" -B scripts/coord.py start M1-03-A --goal '核对缺片补偿' --issue audio-gap --write backend/tests/test_example.py
"/Users/shenminghui/FinIntel-engineering/backend/.venv/bin" -B scripts/coord.py board
```

1. **新对话**。本机已信任项目的启动与分叉事件，使用 [.codex/hooks.json](../../.codex/hooks.json) 只读报告登记数和待合入数。第一次需在 Codex 设置的 Hooks 中检查命令并信任，CLI 可用 `/hooks`。由用户自行审核，未信任或不支持该事件时只执行 AGENTS 规则。钩子不读取用户输入、不建立任务、不写入状态，不为普通问答分配工作树。恢复旧对话不追加接管。
2. **开始开发**。确定范围后由 Codex 调用 start。优先给稳定子任务号，确实没有时省略，由目标生成 LOCAL 编号。同一对话相同认领重复执行返回原树。其他对话、目标或路径冲突仍沿用 [P1](coord.md) 事务拒绝。工具不会推测未声明的业务目标。开工回复写清编号和分支，方便用户核验。
3. **未登记提示**。start、claim、check、extend 在写事务外检查各工作树中的暂存、未暂存及未忽略新增路径。跳过发布挂载、失效目录与对话附件。单树最多等 1.5 秒，整体扫描预算 8 秒，未核实单列。旧树可能只剩历史改动，路径交叉为提示，不能据此抢占、删除或认定对话活跃。核对分支与对应段落，实质冲突先协调；只保留已认领的新树。仅有历史提交、未留下文件改动的进程、独立克隆和另一台机器需另查。
4. **查看**。用户说“刷新协作看板”时，Codex 执行 board 并返回输出文件链接。每次基于只读事务和 Git 状态，原子替换主仓库私有目录 `.finintel-coord/board.html`。独立离线快照不启动服务器、不自动轮询，不需要产品账号。看板显示任务目标、对话标识尾号、更新时间、分支、等待和执行、交付、回归及未登记工作树。没有任务时显示空状态；失败不覆盖上次文件，请核对生成时间。未登记改动默认折叠，可用 Tab、回车展开，关闭文件返回原对话。只在本机查看，不外发。
5. **后续**。仍按 [P2](coord-p2.md) 集成、授权发布和交接。异常退出的作业可能留在只读快照，先运行 status 核实。没有常驻服务或系统级命令拦截，绕过工具的操作不会自动获得资源锁。

## 验证

2026-12-30。通过 unit 队列执行 `python -B -m pytest -qx scripts/test_coord_observe.py`，4 项通过。覆盖同会话复用、跨会话互斥、未登记暂存和本地文件保留、转义、启动事件输入输出及缺库拒绝。通过 browser 队列用独立离线 Chrome 和模拟数据验证 1280、390、320 宽度，无横向溢出，键盘可展开，页面无脚本。Ruff 与 mypy 通过。主线合并树证据见 `queue COORD-LOCAL` 和 `evidence COORD-LOCAL`。桌面端首次审核及新会话自动触发仍待实际确认。
