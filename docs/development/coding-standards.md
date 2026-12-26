# Codex 开发规范 V1.0

- 领域层定义不变量及类型；application/workflow组织事务和用例；provider/infrastructure实现端口；API/worker/collector/scheduler入口不得绕过服务层。避免跨模块直接写表，模块间以服务/事件契约协调；SQLAlchemy session 按请求/短任务事务作用域；外部请求/长文件操作不持DB锁。
- Python 3.12，uv、Ruff、mypy、pytest；使用 async I/O、明确取消/超时，CPU阻塞与 FFmpeg 子进程隔离；Pydantic v2严格模型、Decimal、aware datetime、统一异常分类。前端 strict TypeScript、pnpm、TanStack Query服务状态、Zustand布局状态，生成API类型；遵循 design-tokens、可访问性及安全Markdown。
- 变更流程：任务ID→阅读引用→计划→最小实现→测试→review→进度证据。未锁定依赖先 POC，不凭空固定版本。迁移 forward-only 优先、可逆时提供 downgrade，不自动生产执行；涉及数据破坏必须有人工批准与恢复方案。
- PR/commit 示例 `feat(capture): [M1-02] add session lease`；一次提交单一意图。交付内容需包含新增测试、接口/Schema变化、兼容性及迁移影响；如修改已批准决策，先 ADR、用户确认再改代码。
- 真实调用需明确授权范围、账号、预算和目的；fixture/日志/trace/PR不得包含 cookie/key；使用临时数据目录。禁止把业务“成功”模拟接口替代真正实现；stub 明确 not implemented。
- 正式库只用 [Alembic 增量迁移](../../backend/alembic/versions/)，参考 DDL 不重复执行。页面按阶段实现，未接入路径明确标为规划或不可用。

## 共性问题和现行说明

1. 从用户指出的现象复现问题。按共享组件、调用方、任务标识、接口字段和界面文案查找所有同因入口，覆盖正常、异常、旧版本与不同终端。先核实哪些业务规则确实相同，再抽取共用实现。保留权限、历史输入和业务语义差异。
2. 以当前代码和可复现行为核实现状。用户新决定单列变更范围。同步更新需求、设计、接口说明、开发计划及验收条件。未实现目标注明规划，历史证据注明当时范围和后续替代规则。代码中未达到的安全条件或验收要求继续登记为缺口。
3. 事实清单优先由实际定义生成，避免多处抄写。界面与服务端分别定义时，使用契约测试逐项比对。对无法自动核验的交互、说明和例外，记录复核证据及未测范围。执行[一致性检查](testing.md#代码与现行文档一致性)，在进度中区分离线结果与真实验收。
