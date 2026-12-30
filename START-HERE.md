# FinIntel 开发入口

**先核对 [HS-07/08 主线角色](docs/development/HS-07-08.md)**。用 Git 公共目录定位主工作区。存在 `.finintel-coord/home-dev-only` 时，Mac 是保留副本，禁止在此认领、开发、合入或向 CI 发送。新建及恢复对话都须从已配对的 home-dev 读取最新规则，在 `~/src/FinIntel-engineering` 核对 `.finintel-coord/primary-home-dev`、版本和调度库。下文协作步骤和主工程解释器路径均以该主机为准。旧树保留待原负责人核对，禁止跨机 attach。失联、角色不明或矛盾时停止写入，不重新初始化。Mac 正式服务仍在实际目标上单独执行发布门禁。

**当前唯一目标是[完成 M1 并过渡到 M2](docs/development/delivery-plan.md#完成-m1-并过渡到-m2)。** 先查[73 项对照表](docs/development/delivery-map.md)目标行，核对实际状态。优先复查[本轮核销与交接](docs/development/delivery-plan.md#本轮核销与交接)。M1-02、14 等待自然样本时推进 D09 音频评测和首次总结验收。首次交接已完成，见[本机主线发布与待验项](docs/development/release-20261229.md)。已有证据只补缺口，默认单任务，按计划控制 Token。文档排期不触发开发、定时或部署。

先读 [AGENTS.md](AGENTS.md) 和[架构修订表](docs/architecture/decisions.md)，再按 ID 读取[任务](docs/development/backlog.yaml)及[进度](docs/development/progress.yaml)。在仓库根目录执行以下只读命令。省略 ID 会列出进行中的任务，追加 `--full` 可读该项全部要求。

```sh
backend/.venv/bin/python scripts/task_context.py M1-02
```

**每次新功能开发或模块重构，必须先到 GitHub 搜索优秀同类开源项目，阅读关键源码和测试，对比方案并记录证据，再确定技术方案、开始编码。** 按[调研与接入规则](docs/development/open-source.md)执行，评审时按[开发规范](docs/development/coding-standards.md#强制前置调研)核对。

重构从[确认清单](docs/product/confirmed/README.md)、[全端规范](docs/design/experience.md)和[新批次](docs/development/roadmap.md)定位。按单项查询用 `backend/.venv/bin/python scripts/task_context.py --decision D17-02`，默认不展开历史材料。

先看[产品功能全景与缺口](docs/product/capabilities.md)。同一命令加 `--module 直播 --pending` 可反查模块及未通过的前置，单用 `--pending` 列出全部待验和未开始任务。

## 四层资料结构

按 [ADR-310](docs/adr/ADR-310.md) 只查任务相关段落，交付时更新受影响的层。

1. **当前实现**。从[自动生成的 Web 清单](docs/design/web-current.md)和[API 入口](docs/architecture/api-endpoints.md)定位源码和注册条件，用[契约测试](docs/development/testing.md#代码与现行文档一致性)核对实际行为。生成清单从源码刷新。
2. **产品目标**。在 [PRD](docs/product/PRD.md) 和 [UI/UX](docs/design/ui-ux.md) 写明预期行为，未实现部分标为规划。用[开发计划](docs/development/backlog.yaml)、[验收映射](docs/development/traceability.md)和 [POC 矩阵](docs/development/poc-matrix.md)追踪依赖和验收条件。
3. **关键决策**。在 [ADR](docs/adr/README.md) 记录选择原因、适用范围、审批状态和替代关系。跨模块变更同步[架构修订表](docs/architecture/decisions.md)。
4. **历史证据**。测试、发布、故障和复盘详见对应版本的报告。[进度表](docs/development/progress.yaml)保留任务状态、待验项与证据路径，仅在追溯时按[归档说明](docs/history/README.md)读取原始记录。

## 直播监控

[开发路线](docs/development/roadmap.md)按 ADR-168 优先推进 M1 直播闭环，[M1-05](docs/development/M1-05.md) 已启用新关场封装，副本回收仅做合成演练，真实回收须等 M1-02 正式通过。
[M1-14](docs/development/M1-14.md) 为 P0，跟进 Worker 逐实例发布、中断续接、积压追赶和费用核对。按专项报告区分隔离验证、部署和真实验收。

[实际轮询](backend/src/finintel/collection/live_poll.py)按平台账号隔离，正常周期 5 秒。自动绑定未命中允许手填核验（ADR-058）。B 站核验标准房间和 UID。抖音已核验房间优先走 `web/enter`，保留按数字 UID 查询开播状态及当次房间经 reflow 解析长期绑定的路径（ADR-029、ADR-030、ADR-149、ADR-150）。异常不清空已有绑定，UNKNOWN 不确认下播。详见[绑定与取流](docs/architecture/live-room-binding-v2.md)。
