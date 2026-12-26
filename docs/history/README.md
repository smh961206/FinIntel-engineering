# 历史证据与查找方法

日常开发从[任务入口](../../START-HERE.md)开始。这里保留旧版本的背景、部署和验收边界。历史记载中的“当前”“已通过”仅指对应版本和范围。

| 需要追溯 | 位置 |
|---|---|
| ARCH 表之外的原始决策摘要 | [截至 ADR-309](decisions-through-309.md)，审批以[各项 ADR](../adr/README.md)为准 |
| 直播间绑定旧规则 | [V1.1](live-room-binding.md) 已被 [V2](../architecture/live-room-binding-v2.md) 取代 |
| 任务状态、证据路径、剩余验收 | [主表](../development/progress.yaml)的 `tasks.<ID>`，`history` 指向从该任务移出的字段，如 [M1-02](progress/M1-02.yaml) |
| 跨任务专项、发布、回退、旧环境核验 | [跨模块记录](progress/cross-module.yaml)，按原字段名检索。少量由检查或在途评审直接引用的字段仍在主表 |
| 首次设计交付 | [文件清单](bootstrap/MANIFEST.sha256)、[设计](bootstrap/design-validation.txt)、[运行时](bootstrap/runtime-validation.txt)、[AI](bootstrap/ai-validation.txt)均为早期快照，清单内路径相对当时的仓库根目录 |
| 原始证据、SBOM、扫描结果 | 保留在各任务的 `evidence/` 及 [供应链报告](../development/supply-chain/reports/) 原路径，供清单、门禁及审计复查 |

POC-03 的最终清单还校验本机保存的 32 个 Git 忽略日志。仅用 Git 快照无法独立复现这一审计。保护这些原始文件，不把忽略规则当作删除依据。详见[本轮校对记录](alignment-20261226.md)。

[搜索配置](../../.ignore)让普通 `rg` 跳过历史、原始证据、供应链报告、uv 和 pnpm 锁文件，以及 Web 生成的 OpenAPI 类型与事件校验器。Git、程序读取和校验脚本不受影响。查依赖或生成代码时直接指定文件，追溯证据时只在目标目录内扩展搜索范围。

```sh
rg -n 'fastapi' backend/uv.lock
rg --no-ignore -n 'reading_release_308' docs/history/progress
rg --no-ignore -l 'CAP-02' docs/development/poc/POC-03/evidence
```

进度主表 2.63 将 2.62 的专项明细移到归档，原字段名保持不变。旧工具如需完整视图，将 `cross_module_history` 指向的映射并入根节点，各 `history` 映射并入相应任务，当前字段优先。新增工作在主表更新状态和待验项，在对应任务报告记录命令、结果和适用版本，主表用 `evidence` 引用。未启动任务的设计材料放在 `requirement_documents`。

## 私有归档与恢复

用 `backend/.venv/bin/python -B scripts/evidence_archive.py export` 为当前提交生成独立 ZIP 和逐文件 SHA-256 索引。默认写入仓库同级的 `FinIntel-engineering-evidence/`，目录仅限当前用户，已有版本拒绝覆盖。只打包 Git 提交中的开发资料、历史、ADR 和 POC-03 所需的代码及许可。另补最终清单列出且摘要匹配的本机日志。不扫描运行数据、凭据或未登记日志。原始清单和归档索引作用不同，同一磁盘副本仍需要异地备份。

在可信本机用 `backend/.venv/bin/python -B scripts/evidence_archive.py verify <压缩包路径>` 逐项核对，可加 `--restore <仓库外不存在的新目录>`。恢复后用项目解释器执行恢复目录下的 `scripts/poc03_closeout_audit.py`。索引可检测损坏，不能证明外来归档可信。现有测试和发布脚本仍读取原路径，保留仓库和本机原件。
