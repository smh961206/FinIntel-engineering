# FinIntel 开发入口

先读 [AGENTS.md](AGENTS.md) 和[架构修订表](docs/architecture/decisions.md)，再按 ID 读取[任务](docs/development/backlog.yaml)及[进度](docs/development/progress.yaml)。在仓库根目录执行以下只读命令。省略 ID 会列出进行中的任务，追加 `--full` 可读该项全部要求。

```sh
backend/.venv/bin/python scripts/task_context.py M1-02
```

1. 找实现时从[现行 Web 清单](docs/design/web-current.md)、[API 入口](docs/architecture/api-endpoints.md)和[契约状态](docs/development/contract-status.md)定位源码、注册条件与测试。规划占位、历史部署和正式验收分开记录。
2. 按任务查[验收映射](docs/development/traceability.md)、[POC 矩阵](docs/development/poc-matrix.md)、[需求](docs/product/PRD.md)、[界面](docs/design/ui-ux.md)及[对应决策](docs/adr/README.md)。默认只读关联段落。查旧证据见[归档说明](docs/history/README.md)。
3. 交付时按[一致性检查](docs/development/testing.md#代码与现行文档一致性)同步文档与证据。[路线](docs/development/roadmap.md)按 ADR-168 优先推进 M1 直播闭环，M1-05 须等 M1-02 正式通过。

## 直播监控

[实际轮询](backend/src/finintel/collection/live_poll.py)按平台账号隔离，正常周期 5 秒。自动绑定未命中允许手填核验（ADR-058）。B 站核验标准房间和 UID。抖音已核验房间优先走 `web/enter`，保留按数字 UID 查询开播状态及当次房间经 reflow 解析长期绑定的路径（ADR-029、ADR-030、ADR-149、ADR-150）。异常不清空已有绑定，UNKNOWN 不确认下播。详见[绑定与取流](docs/architecture/live-room-binding-v2.md)。
