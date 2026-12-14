# POC-06 本地 Embedding、中文混合检索与 pgvector 实施报告

- 任务：POC-06 Embedding 和中文检索
- 日期：2026-12-14
- 依赖：POC-02（已通过）
- 授权范围：`offline`；本机 CPU、公开 MIT 模型、合成财经数据、临时 PostgreSQL 17/pgvector
- 验收：EMBED-01、DB-10、AI-10
- 关联架构：ARCH-07、ARCH-13、ARCH-39、ARCH-52；ADR-007
- 结论：**PASSED_OFFLINE_POC_SCOPE**

本任务没有访问平台账号、调用付费模型、搜索服务或金融接口。模型首次下载使用公开
Hugging Face 仓库，权重保存在 Git 忽略目录，不进入仓库。

## 1. 模型与运行环境

| 项目 | 实际值 |
|---|---|
| 宿主 | Apple M2，arm64，8 CPU，16 GiB，macOS 26.7.3 |
| Python | 3.12.12 |
| PostgreSQL | 17.12（Debian 17.12-1.pgdg13+1），linux/arm64 临时容器 |
| pgvector / pg_trgm | 1.0.0 / 1.6 |
| 模型 | `BAAI/bge-small-zh-v1.5` |
| 固定提交 | `7999e1d3359715c523056ef9478215996d62a620` |
| 权重 SHA-256 | `354763b9b1357bc9c44f62c6be2276321081ed2567773608c0d0785b61d5a026` |
| 维度/池化/归一化 | 512 / CLS（官方 `1_Pooling/config.json`）/ L2 归一化 |
| 查询前缀 | `为这个句子生成表示以用于检索相关文章：`，仅加于短查询，不加于 passage |
| 许可 | MIT；完整文件哈希见 `evidence/poc-v1/environment.json` |

实际运行中 10,000 个 passage 的输出全部为 512 维有限值，逐行 L2 范数为 1；查询与
passage 采用官方推荐配置。模型加载 2.976 秒；4 线程、batch 64 编码 10,000 条耗时
35.620 秒（280.743 chunk/s），加载后进程 RSS 379,060,224 B，编码后
419,594,240 B。单条查询编码 P50 4.963 ms、P95 6.995 ms。上述数据只代表本次 arm64
主机，不是产品性能承诺。

依赖由 `poc/POC-06/uv.lock` 锁定。关键实测版本为 torch 2.15.0、transformers 5.24.1、
jieba 0.42.1、psycopg 3.3.10、pgvector 0.5.1、numpy 2.5.5。

## 2. 数据与实现

评测集为明确标记的确定性合成财经数据，不含真实博主或用户内容：

- 10,000 个 chunk，其中 9,942 个合成填充块、58 个种子/干扰块；
- 9,992 个逻辑作品；8 组跨平台重复发布共享同一 `logical_content_id`；
- 96 条标注问题：24 条证券代码、16 条精确数字/百分比、24 条语义复述、12 条跨博主
  对比、12 条过滤/as-of、8 条政策简称；
- 包含 `600519`、`588000`、前导零 `000001`、百分比、金额、博主/平台/发布时间过滤、
  未来才可得的 `available_at` 干扰记录和跨博主观点冲突。

实现位于 `poc/POC-06`：

- `FinanceTokenizer`：jieba 搜索模式、财经词表和 NFKC 规范化；代码、数字/单位、日期
  独立形成精确 token，规范化 `75.0%` 与 `75%`，保留前导零。
- `RetrievalDatabase`：独立临时 `poc06` schema；`simple` tsvector/GIN、
  `pg_trgm`、精确 token 数组 GIN、pgvector；所有通道先执行相同的博主、平台、发布时间
  和 `available_at <= as_of` SQL 条件。
- 模型隔离：`embedding_models(id, model_key, dimensions, config)` 与
  `embeddings(chunk_id, model_id, dimensions, embedding)` 复合外键和
  `vector_dims(embedding)=dimensions` 约束；查询始终限定当前 model/dimensions。
- `rrf_fuse`：每通道最多取 50 个不同逻辑结果，`score = Σ 1/(60+rank_i)`；以
  `logical_content_id` 去重，保留全部平台发布来源；默认每位博主最多 2 条后再回填。
- HNSW 使用 `m=16, ef_construction=64` 的 512 维表达式部分索引，比较迭代/非迭代
  扫描、`ef_search=40/100/200`、自然计划和强制索引计划；结果不足 50 时精确回退。

## 3. 检索评测结果

下表延迟为查询编码加对应数据库检索；混合检索延迟包含四通道和 RRF，不含初始模型加载。

| 管线 | Recall@10 | Recall@20 | 精确代码 Recall@10 | MRR@10 | nDCG@10 | 端到端 P95 |
|---|---:|---:|---:|---:|---:|---:|
| 仅精确向量 | 0.989583 | 0.989583 | 1.000000 | 0.940972 | 0.952783 | 74.570 ms |
| 仅 FTS/GIN | 1.000000 | 1.000000 | 1.000000 | 0.926997 | 0.939634 | 209.263 ms |
| RRF 混合 | **1.000000** | **1.000000** | **1.000000** | **0.942708** | **0.953594** | **421.384 ms** |
| RRF 混合（关闭博主上限） | 1.000000 | 1.000000 | 1.000000 | 0.942708 | 0.953789 | 421.384 ms |

四通道数据库耗时 P95：精确 token 30.585 ms、向量精确检索 69.573 ms、FTS/GIN
204.317 ms、pg_trgm 159.009 ms。P95 低于 3 秒门槛，主要成本来自全量 pg_trgm/FTS
扫描，而不是 BGE 查询编码。

所有查询类别的混合 Recall@20 均为 1.0；过滤/as-of 泄漏为 0。跨平台重复示例
`logic-001` 在四条通道均有贡献，最终只输出一次，同时保留 `source-f001`（B站）和
`source-d001`（抖音）两个来源。

RRF 在本合成的受控集上提高了排序指标：MRR 0.942708 高于仅向量 0.940972 和仅词法
0.926997；nDCG 0.953594 为四者最高。仅词法也达到 Recall@20=1.0，说明该合成集的
标注较为词法友好，不能据此声称真实内容上混合检索必然优于词法检索。关闭博主上限
时 nDCG 为 0.953789，与默认策略差 0.000195，Recall/MRR 不变；POC 保留多样性策略，
真实跨博主样本上的收益仍需 M4-01 验证。

## 4. 精确向量与 HNSW 决策

| 配置 | P95 | 未过滤 Recall@20 | 过滤后 Recall@20 | 全部 Recall@20 |
|---|---:|---:|---:|---:|
| 精确余弦，无 HNSW | 49.017 ms | 1.000000 | 1.000000 | 1.000000 |
| HNSW 强制索引，迭代，ef=40 | 51.071 ms | 1.000000 | 0.633333 | 0.908333 |
| HNSW 强制索引，迭代，ef=200 | 52.034 ms | 1.000000 | 0.633333 | 0.908333 |
| HNSW 强制索引，非迭代，ef=100 | 54.570 ms | 1.000000 | 0.614583 | 0.903646 |
| HNSW ef=40，自然计划 | 54.682 ms | 1.000000 | 0.631250 | 0.908333 |

HNSW 图构建耗时 2.2296 秒，索引大小 27,295,744 B；数据库从 65.2 MB 增至
92.4 MB（约增加 27.2 MB）。未过滤 HNSW 召回为 1.0，但筛选条件下 pgvector 在索引
扫描后过滤，即便使用迭代扫描，`ef_search` 提高到 200 仍未修复过滤后召回下降；过滤
后仅约 0.63。该结果直接触发了“过滤后召回不足回退精确检索”的必要性，也说明不能用
未过滤 HNSW 指标代替实际产品过滤负载。

**选择记录：**

1. POC 与初期默认保留精确余弦；10,000 chunk 时精确检索 P95 49.017 ms，没有足够
   延迟收益抵消召回与索引成本。
2. HNSW 保持候选，不在 M4-01 前对包含强约束过滤的通道直接启用。
3. 到 10 万/50 万或延迟不足时，先重测未过滤语义通道与真实过滤组合；过滤查询优先
   精确检索或采用经证明的过滤索引方案，禁止仅因自然计划选中 HNSW 就接受召回下降。
4. 不引入独立向量数据库；当前 pgvector 维度/模型隔离和精确基线正常。

## 5. 实际命令与结果

| 命令 | 退出码 | 结果 |
|---|---:|---|
| `uv lock && uv sync --locked --all-groups` | 0 | 74 个解析包，53 个已安装包，锁定 `poc/POC-06/uv.lock` |
| `uv run --no-sync python -m finintel_poc06.cli download-model --revision 7999e1d...` | 0 | 公开 MIT 权重固定并校验文件哈希 |
| `POC06_MODEL_DIR=... uv run --no-sync pytest -q -m model` | 0 | 1 passed，512 维、CLS、归一化、查询前缀与重复确定性通过 |
| `./scripts/poc06_code_checks.sh` | 0 | Ruff、format、mypy strict 通过；11 passed，2 deselected（模型/真实 DB 分离） |
| `./scripts/poc06_offline_gate.sh docs/development/poc/POC-06/evidence/poc-v1` | 0 | 临时 PG17 集成测试 1 passed；真实 BGE 10,000 条编码与完整门禁通过 |
| `shasum -a 256 -c MANIFEST.sha256` | 0 | 5 个机器证据全部 OK |

门禁结束自动删除容器/网络。机器证据位于
[`evidence/poc-v1`](evidence/poc-v1/)，包含 `summary.json`、`environment.json`、
`dataset-manifest.json`、`retrieval-eval.json`、`vector-benchmark.json` 和
`MANIFEST.sha256`。

## 6. 验收范围

| 验收 | POC 范围内结论 | 未覆盖部分 |
|---|---|---|
| EMBED-01 | 固定真实 BGE CPU 权重、512 维、CLS/归一化、查询前缀、内存与吞吐、词汇/数字/检索评测均实测 | 真实财经语料与正式产品模型锁定仍需 M4-01 |
| DB-10 | 真实 PG17/pgvector 10,000 chunk 上比较精确向量与 HNSW，含过滤/延迟/资源与索引选择 | 10 万/50 万规模、linux/amd64 和真实过滤负载未测 |
| AI-10 | 完成 Embedding、RRF、中文混合检索、模型隔离与 HNSW 选型 POC | 80 个真实历史问题、回答忠实度与引用正确率属于 M4-01/M4-02，不能由合成检索集替代 |

## 7. 遗留风险与下一步

- 所有 96 条问题和 10,000 条语料均为合成数据；Recall@20=1.0 只证明机制和实现
  行为，不代表真实博主内容准确率。
- 10 万/50 万规模、linux/amd64、并发查询与长期运行未测；当前不能承诺对应延迟。
- HNSW 过滤后召回下降是当前最关键选型风险；在真实过滤分布上重新评测前不启用为
  默认路径。
- M4-01 必须使用经授权的真实历史内容、80 个真实问题、人工相关性标注和引用检查，
  并复核切块、索引 revision、历史重建及模型升级并行索引。
- 下一未阻塞正式任务是 M1-01（依赖 M0-03、M0-05、POC-03 已满足）；POC-07 仍需
  外部供应商授权与预算，M4-01 仍被 M2-05/M3-02 阻塞。

## 8. 迁移与回滚

未新增 Alembic Revision、正式表、OpenAPI DTO、产品 API 或 Compose 服务。所有数据库
对象只在临时 `poc06` schema，容器使用 tmpfs 并在退出时删除。回滚只需删除
`poc/POC-06`、`scripts/poc06_*.sh` 和本任务文档；不会影响正式数据库或运行中的产品。
