# M2 多 P 与跨视频系列预实施包

- 状态：设计草案，待评审；不是已实现能力
- 日期：2026-12-14
- 决策依据：ADR-037、ADR-038
- 目标任务：M2-01、M2-02、M2-03
- M2-01 正在[离线开发分 P 清单比较](../M2-01/bili-parts-offline-20261227.md)。本包的数据库、接口和工作流仍是待评审草案，M2-02、M2-03 仍为 `not_started`。

本目录把已接受的 B站多 P 和抖音跨视频系列需求展开为进入正式实现前可逐项审查的材料：

| 文件 | 用途 | 评审后进入 |
|---|---|---|
| [data-model-and-migration.md](data-model-and-migration.md) | 目标数据模型、约束、回填和兼容迁移 | M2-01/M2-03 Alembic 评审 |
| [openapi-and-dto.md](openapi-and-dto.md) | 新增资源、命令、ETag/幂等/错误语义 | 正式 `openapi.yaml` 与 DTO |
| [openapi-proposal.yaml](openapi-proposal.yaml) | 可机器校验的 OpenAPI 3.1.1 子集草案 | 合入正式规范 |
| [contract-samples.json](contract-samples.json) | 合法/非法 DTO 样本 | 生成类型与契约测试 |
| [workflow-and-idempotency.md](workflow-and-idempotency.md) | 任务拆分、触发、幂等、并发和恢复 | `dags.yaml` 与 Handler |
| [acceptance-matrix.md](acceptance-matrix.md) | AT-046～052 的可执行验收拆解 | 自动化测试证据 |

本包验证命令：

```bash
backend/.venv/bin/python scripts/validate_m2_preimplementation.py
```

它只校验拟议 OpenAPI 和正反 DTO 样本，不验证运行中服务、数据库或平台能力。

## 本包不做什么

- 不修改当前正式 `openapi.yaml`、生成后的 TypeScript 类型或后端 DTO。
- 不新增 Alembic Revision，不修改现有数据库或执行数据回填。
- 不修改 `config/workflows/dags.yaml`，不新增 Worker 或平台调用。
- 不把静态 YAML/JSON 校验写成 M2-01/M2-03 已通过。

## 已确定的边界

1. B站一个 BV 是发布容器，多 P 以稳定 `cid` 识别；`part_no` 仅是观测顺序。
2. 抖音一个视频 ID 是一个独立发布和内容单元，不拆造多 P。
3. 已知 BV 要复查详情，通过不可变清单差异发现后来新增 P；异常不清空旧清单。
4. 连续性是独立语义关系，不是上传结构。模型只能提议，用户确认后才正式生效。
5. 当前只验收 B站同 BV 多 P、跨 BV 系列以及抖音同平台跨视频系列；跨平台视频组成
   同一语义系列不在本包范围。
6. 每个内容单元有独立媒体、识别、分析和本地时间；系列只是排序关系，不伪造连续总时长。

## 进入编码前必须解决的评审项

以下项目在相应文件中给出了推荐方案，但仍需确认后才能固化到迁移或正式契约：

- 是否接受以 `publication_units` 作为 B站 P 与抖音独立视频的统一内容单元映射。
- 正式 API 是否采用本包建议的“候选决策”“用户创建/修订系列”拆分方式，以及拆分类命令
  是否需要独立异步任务。
- 平台合集字段在没有真实授权证据前保持不可用；是否单列能力 POC，还是只依赖内容证据。
- 连续性的模型质量门槛、人工确认比例和未来自动确认条件；本包默认不自动确认。

评审结果应写入 ADR 修订或实现报告，不在代码中隐式决定。
