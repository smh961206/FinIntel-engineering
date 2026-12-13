# ADR-014 建议草案：镜像漏洞处置、VEX 与限时风险例外

> 历史提案。M0-02 已按用户指令归档为 [accepted ADR-014](../../adr/ADR-014.md)；
> 本文保留 M0-01 提交时状态，不代表当前未批准。

- 状态：superseded by accepted ADR-014
- 关联：ARCH-72、ARCH-77、ARCH-84、SEC-10、DEP-01
- 日期：2026-12-13

## 背景

容器扫描器可能同时发现系统包、直接依赖、构建阶段残留和基础镜像内嵌 SBOM。仅使用全局
`ignore-unfixed` 或降低 severity 会掩盖可修复漏洞；仅依赖单一扫描器也会漏掉解释器内嵌的
静态库。M0-01 的 Alpine Python 候选即出现扫描器 0 High、但 `pyexpat` 实际内嵌
expat 2.9.0 的情况。

## 建议决策

1. Critical 默认阻塞，不进入例外流程。
2. High 若存在修复版本，必须修复并复扫，不得以风险例外替代。
3. High 无修复版本时，只允许逐项、限时、绑定 CVE、组件、安装版本、镜像 Digest 和架构
   的风险例外。
4. 例外最长 30 天，必须由项目负责人明确批准；`proposed`、过期、范围不匹配和报告摘要变化
   均自动阻塞。
5. VEX 只接受有审核人、时区和可校验证据 SHA-256 的 `not_affected` 声明；提议 VEX 不生效。
6. 每次扫描保存完整未过滤 SARIF，策略过滤只作用于判定，不覆盖原始证据。
7. 扫描 manifest 必须绑定扫描器版本、平台、镜像 Digest、报告哈希；镜像重建后必须复扫。
8. 基础镜像选择必须同时满足扫描结果和运行组件证据。扫描器遗漏静态/内嵌组件时，应由运行
   SBOM、解释器版本和动态链接检查补充，不能以“零结果”替代验证。

## 已实现

- `config/security/vulnerability-policy.yaml`
- `config/security/vulnerability-exceptions.yaml`
- `config/security/vex/{proposed,approved}/`
- `make scan-images`
- `make security-gate`
- `make release-check`
- 单元测试覆盖 Critical、可修复 High、proposed/过期/错 Digest 例外和 VEX 证据。

## 待用户审核事项

- 确认上述 30 天上限和 `project_owner` 审批角色。
- 确认 VEX 审核人可以由项目负责人或指定安全审核人担任。
- 批准后把本草案转为正式 ADR；目前不改写 `docs/adr/README.md` 或已批准 ADR 编号状态。

## 影响与限制

- 需要持续维护扫描器版本、漏洞数据库和基础镜像更新。
- 例外需要人工审批和到期复核，不能用自动化忽略替代。
- 当前 linux/amd64 仍未运行验证，不能用本 ADR 代替 DEP-05 双架构门禁。
