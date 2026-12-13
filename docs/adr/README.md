# Architecture Decision Records

ARCH 登记为权威；下列为汇总型 ADR。ARCH-01～84 方向不变；ADR-013、ADR-014、
ADR-015 已由用户接受。ADR-015 已于 2026-12-14 再次修订为平台采集不设请求预算和主机
白名单，POC-03 的 Stage B2/B3 共用一份授权信封。

| ADR | 主题 | 状态 |
|---|---|---|
| [ADR-001](ADR-001.md) | 模块化单体与六服务 | accepted |
| [ADR-002](ADR-002.md) | 持久任务与队列 | accepted |
| [ADR-003](ADR-003.md) | 平台授权与媒体采集 | accepted_direction_poc |
| [ADR-004](ADR-004.md) | 跨平台去重与生命周期 | accepted_direction_poc |
| [ADR-005](ADR-005.md) | 版本与事务一致性 | accepted_direction_poc |
| [ADR-006](ADR-006.md) | AI Runtime与受控工具 | accepted_direction_poc |
| [ADR-007](ADR-007.md) | 混合检索 | accepted_direction_poc |
| [ADR-008](ADR-008.md) | REST与SSE | accepted_direction_poc |
| [ADR-009](ADR-009.md) | 部署与配置安全 | accepted_direction_poc |
| [ADR-010](ADR-010.md) | 外部输入与供应链 | accepted_direction_poc |
| [ADR-011](ADR-011.md) | 观测及备份恢复 | accepted_direction_poc |
| [ADR-012](ADR-012.md) | 实施与发布门槛 | accepted_direction_poc |
| [ADR-013](ADR-013.md) | 单上游短 Spool 与独立音频 Worker | accepted |
| [ADR-014](ADR-014.md) | 镜像漏洞处置、VEX 与限时风险例外 | accepted |
| [ADR-015](ADR-015.md) | 平台采集不设请求预算与主机白名单 | accepted |

新决策使用模板：背景、候选、选择、状态、约束、影响、迁移/回滚、验证证据、批准人及日期。不得用新增 ADR 默默覆盖用户确认。
