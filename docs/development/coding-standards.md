# Codex 开发规范 V1.0

- 领域层定义不变量及类型；application/workflow组织事务和用例；provider/infrastructure实现端口；API/worker/collector/scheduler入口不得绕过服务层。避免跨模块直接写表，模块间以服务/事件契约协调；SQLAlchemy session 按请求/短任务事务作用域；外部请求/长文件操作不持DB锁。
- Python 3.12，uv、Ruff、mypy、pytest；使用 async I/O、明确取消/超时，CPU阻塞与 FFmpeg 子进程隔离；Pydantic v2严格模型、Decimal、aware datetime、统一异常分类。前端 strict TypeScript、pnpm、TanStack Query服务状态、Zustand布局状态，生成API类型；遵循 design-tokens、可访问性及安全Markdown。
- 变更流程：任务ID→阅读引用→计划→最小实现→测试→review→进度证据。未锁定依赖先 POC，不凭空固定版本。迁移 forward-only 优先、可逆时提供 downgrade，不自动生产执行；涉及数据破坏必须有人工批准与恢复方案。
- PR/commit 示例 `feat(capture): [M1-02] add session lease`；一次提交单一意图。交付内容需包含新增测试、接口/Schema变化、兼容性及迁移影响；如修改已批准决策，先 ADR、用户确认再改代码。
- 真实调用需明确授权范围、账号、预算和目的；fixture/日志/trace/PR不得包含 cookie/key；使用临时数据目录。禁止把业务“成功”模拟接口替代真正实现；stub 明确 not implemented。
- 不要求一开始建立所有73表和页面空壳；逐阶段迁移和实现，最终达到完整契约；对未实现路径显式不可用。保持原数据库 DDL 和扩展作为参考，避免双重应用。
