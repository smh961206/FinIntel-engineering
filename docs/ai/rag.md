# RAG Pipeline V0.4

> [POC-06](../development/poc/POC-06/report.md)已在本地 CPU、临时 PG17 与合成财经数据上完成离线验证。下文为 M4-01 检索和 M4-02 研究规划，真实语料、引用与产品性能仍待验收。

```mermaid
flowchart TD
  A[Current and historical DocumentVersion] --> B[Chunk by source boundaries]
  B --> C[Chinese lexicon segmentation / GIN / trgm]
  B --> D[Local Embedding / pgvector]
  Q[Question + scope] --> E[Entity / date parsing]
  E --> C
  E --> D
  E --> F[Structured entity/event/view query]
  C --> G[RRF ranking]
  D --> G
  F --> G
  G --> H[Deduplicate and rerank optional]
  H --> I[Context with frozen anchors]
  I --> J[Mode-specific answer + citation validation]
```

1. 索引对象：原始/校对逐字稿、原文、时间轴、情报、观点、预测、核验与报告；当前版本默认检索，历史版本按显式查询。已归并作品只计一份逻辑结果，保留发布来源。人工修订/归并/解除/删除通过 outbox 重建可重建索引，旧引用仍指向旧资产。历史报告引用优先原始锚点而非重新搜索当前内容。
2. 切块按主题、段落、分P、anchor 边界，候选 350～600 中文字符或 token-aware 约512 tokens内（按真实 tokenizer 上限截断；含前缀预算），相邻50～80字符重叠候选；不把两个作品/博主拼成一个块。语义块保持完整单位和原话。索引 revision 包含 tokenizer、词库、chunker 及模型版本；search_chunks 保存版本与 anchor，embedding_models 保存模型 SHA/维数/归一化与指令策略。模型更换并行重建，评测通过后切换 active config；历史向量不可混用。BGE-small-zh-v1.5 CPU 512维候选，采用模型官方推荐查询前缀与归一化策略，POC 实测。无向量时降级到全文+结构检索并标注，不阻塞采集。
3. 检索先解析标的/代码/博主/时间范围，处理别名和精确数字，区分证券名称与市场。强约束过滤在各通道执行，不允许向量召回后漏过滤；as_of 要过滤来源可得时间，后发报告引用不可穿越截止。中文预分词 + PostgreSQL simple config/GIN + pg_trgm，股票代码及精确金额另走结构化查询。每通道 top 50 候选，RRF=Σ 1/(60+rank_i)（k=60 候选），对同源重叠块和归并作品去重；按用户问题保留跨博主多样性，不能因去重丢不同观点。可选 rerank 后 top 8～15 块候选，扩大检索需受限。初期精确向量，HNSW POC 达规模/延迟需求再启用，过滤后召回不足回退精确检索。
4. Context Builder 以 token 预算裁剪，保留问题、模式、截止、原文片段、来源引用表、核验结果与冲突；不把模型生成的旧总结当唯一事实来源。查询跨日期需明确区间、交易日历和报告截止；搜索无结果或覆盖不足说明限制。所有引用以 host ref 冻结；结构化 answer 逐项语义校验。云端生成模式仍可能传送本地上下文，UI 应说明；真正离线模式需未来本地模型配置，不暗中回退云端或联网。
5. 性能候选：3秒内检索（不含 LLM）；精确检索基准数据集规模分层，例如1万/10万/50万 chunks，测 P50/P95、索引重建时间、CPU/RAM。评测 exact-code recall@10、Recall@20、MRR/nDCG、过滤泄漏=0、来源命中和回答忠实度。对同义词、错别字、前导零、数字、日期、复述、博主对比建立标注集，不能只用向量相似度作为质量指标。详见 evaluation.md。
