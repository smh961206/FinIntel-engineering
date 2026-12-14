# POC-06：本地 Embedding、中文混合检索与 pgvector

本目录只在临时 PostgreSQL 17 和本地 CPU 上验证：

- `BAAI/bge-small-zh-v1.5` 固定提交、512 维 CLS 向量、官方查询前缀、归一化及 CPU 延迟/内存；
- 中文预分词 + `simple` tsvector/GIN + `pg_trgm` + 精确代码/数字 + pgvector；
- 每通道 top 50 的 RRF(k=60)、同逻辑作品去重、跨平台来源保留与博主多样性；
- 10,000 个 chunk 的真实模型向量上，精确余弦与 HNSW 的召回、延迟、索引大小和查询计划。

评测语料是明确标注的确定性合成财经样本，不是真实博主内容，也不替代 80 个真实历史
问题的产品评测。所有数据库对象位于临时 `poc06` schema；不修改正式迁移或产品 API。

## 准备公开模型与依赖

```sh
cd poc/POC-06
uv sync --locked --all-groups
uv run python -m finintel_poc06.cli download-model \
  --revision 7999e1d3359715c523056ef9478215996d62a620
```

模型通过 Hugging Face 公开仓库下载到用户缓存，不提交到 Git，不使用账号或密钥。

## 离线检查

```sh
./scripts/poc06_code_checks.sh
./scripts/poc06_offline_gate.sh /tmp/finintel-poc06
```

门禁脚本启动固定 digest 的 disposable PG17/pgvector，运行真实模型、数据库评测与故障
断言，生成证据后删除临时容器。首次仍需已准备好的模型缓存和锁定依赖。
