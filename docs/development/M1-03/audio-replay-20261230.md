# M1-03 快首批离线重放与旧清单边界

2026-12-30 北京时间。D09-03、04，延续[同源音频实验](audio-batches-20261230.md)。上一轮用同一组片对照三种分批，但尚未检验中途丢失内存、补投和旧清单。此次仅验证候选分批的可重放性，不切换录制器、真实批次、付费策略或业务任务。

## 调研和落点

12 月 30 日在 GitHub 重新检索 `OffsetSeqLogSuite`、`OffsetSeqLog`、`MetadataV3SerializerTest`、`MetadataSerializers`，阅读源码及用例，另查两项目官网发布记录。两仓均未归档。对照新旧配置、未完整写入、未知版本和重启复读。只借鉴设计，不引入分布式框架、JVM 和额外存储，不复制源码，依赖、NOTICE、SBOM 不变。

- Apache Spark [babefceb](https://github.com/apache/spark/commit/babefceb077c29f056bf6728008055089e5844dd) 在 12 月 30 日维护 SQL 联接，[发布记录](https://spark.apache.org/news/)含 4.3.0，[Apache 2.0](https://github.com/apache/spark/blob/babefceb077c29f056bf6728008055089e5844dd/LICENSE)。[偏移日志](https://github.com/apache/spark/blob/babefceb077c29f056bf6728008055089e5844dd/sql/core/src/main/scala/org/apache/spark/sql/execution/streaming/checkpointing/OffsetSeqLog.scala#L60-L98)先识别版本，再按对应规则读元数据和位置。[重启测试](https://github.com/apache/spark/blob/babefceb077c29f056bf6728008055089e5844dd/sql/core/src/test/scala/org/apache/spark/sql/execution/streaming/OffsetSeqLogSuite.scala#L63-L85)用与旧配置相反的启动值复核恢复。借鉴按原配置重放。仅凭已处理序号不能确认同一录制、媒体和断点。
- Apache Flink [73016c44](https://github.com/apache/flink/commit/73016c44d024cff4bed0016aa67827cbf1df8da9) 在 12 月 28 日维护定时任务异常传递，[发布页](https://flink.apache.org/downloads/)列出 2.4，[Apache 2.0](https://github.com/apache/flink/blob/73016c44d024cff4bed0016aa67827cbf1df8da9/LICENSE)。[版本分派](https://github.com/apache/flink/blob/73016c44d024cff4bed0016aa67827cbf1df8da9/flink-runtime/src/main/java/org/apache/flink/runtime/checkpoint/metadata/MetadataSerializers.java#L32-L62)明确拒绝未知格式。[序列化实现](https://github.com/apache/flink/blob/73016c44d024cff4bed0016aa67827cbf1df8da9/flink-runtime/src/main/java/org/apache/flink/runtime/checkpoint/metadata/MetadataV3Serializer.java#L60-L103)与[文件往返测试](https://github.com/apache/flink/blob/73016c44d024cff4bed0016aa67827cbf1df8da9/flink-runtime/src/test/java/org/apache/flink/runtime/checkpoint/metadata/MetadataV3SerializerTest.java#L208-L250)分开验证存储与恢复。借鉴真实临时文件重读，不引入多种状态后端或通用版本注册表。

本地 [RollingIndex](../../../backend/src/finintel/recording/rolling.py)发布五片清单，[dispatch](../../../backend/src/finintel/recording/dispatch.py)核对路径、摘要、录制身份、片数与顺序，按固定五片窗口及缺口分组。已发布清单必须留在该路径，不能套用快首批切点。只在[离线重放脚本](../../../scripts/evaluate_audio_batches.py)保存候选实验的版本、同一运行及代次、逐片到达时间和内容摘要、等待参数、已冻结分批。重启时重新计算并逐项比对，从已确认的批次之后继续。候选数据不写入正式清单。

## 复核结果

- [补投与重启](../../../scripts/test_audio_batch_resume.py)新增 23 项。用独立 Python 进程读临时文件，重启时故意把 24 秒与 25 秒配置对调，按已确认记录恢复。第七片在第 42 秒封口，24 秒等待已先截出第 3～6 片，25 秒等待能纳入第 7 片。重启前后的批次合起来与同一策略从头算完全一致。已确认末批再读时新增为零。
- 在含 1.2 秒缺口和 640 毫秒尾音的样本上，从 0 至 4 片五个位置重读，再次补投未确认输入得到同一候选记录。尾批不沿用缺口之前的上文。错场、错轮、旧代次、摘要改变、时钟倒退、媒体变化、分批不一致、未知版本、截断、前缀缩短、重开和末批追加等均被拒绝。
- 使用现行 RollingIndex 输出第 5、10 片滚动清单，在连续和带缺口两种输入上先后读回。实验入口明确拒绝旧清单，旧文件字节不变，原派发读取器仍返回原分组。该试验只证明两种格式隔离，不允许新旧格式相互替换。
- [同源实验](../../../backend/tests/integration/audio_batches_pg.py)用临时 PG17 中生成的会话、录制标识和 11 片合成 PCM 逐片摘要，在第 42 秒重放。重放后继续走原切分、校对、排版与逐笔对账。相同的 60.64 秒合成音频和两种到件顺序仍符合[原计数和金额断言](audio-batches-20261230.md#同源实验)。不把替身账本计为支出。

在 backend 执行 `PYTHONPATH=src:tests:../scripts PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -B -m pytest -q --tb=short -p no:cacheprovider ../scripts/test_audio_batch_resume.py ../scripts/test_evaluate_audio_batches.py tests/test_r4_audio_tail.py`，74 项通过。对 `../scripts/evaluate_audio_batches.py ../scripts/test_audio_batch_resume.py tests/integration/audio_batches_pg.py` 执行 `ruff format --check`、`ruff check` 及 `MYPYPATH=tests:tests/integration:../scripts mypy --follow-imports=silent` 均通过。01:51:42 当前主线 `backend/.venv/bin/python -B scripts/check_live_recovery.py --service collector` 无受保护对象，仓库根目录运行 `bash scripts/test_m1_pipeline.sh --audio-batches`，6 项通过。以上退出码均为 0，无跳过。

实验使用同次录制的相对时间轴和外部保存的记录摘要，未证明真实重启后可取得全部封口时刻。确认的是分组边界，仍需分别核对业务任务、媒体和账本。未切换五片基线，没有实际录制器中断、生产存储变更、平台请求或付费。回退只涉及脚本、隔离用例及文档。下一步仍按真实样本核验有效语音到四阶段可读时间、缺口恢复和费用。
