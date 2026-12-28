# POC 注册及证据矩阵 V1.0

各项阈值沿用采集、数据库、AI 评测与运行时验证契约。QUEUE-01、EMBED-01 保留独立门槛。真实调用需另行授权。

每份报告按以下要点记录。

1. 标明 ID、关联 ARCH 与任务、日期、提交、硬件、系统、容器及依赖版本。
2. 列明假设、量化验收条件、授权和预算范围、样本来源与授权、数量及 fixture 哈希。
3. 记录复现及清理步骤、命令、退出码、脱敏证据路径、结果、时延、失败、费用和覆盖范围。不得附凭据、签名链接或未脱敏日志。
4. 说明限制、风险、下一步及是否需要 ADR。标明 `NOT_RUN`、`BLOCKED`、`MOCK_ONLY`、`FAILED` 或 `PASSED`。未实测保留 `NOT_RUN`，文档和模拟结果不能证明真实服务验收通过。

| ID | 验证内容 | 负责任务 | 当前状态 |
|---|---|---|---|
| AT-061～063 | [直播与作品轮询对比](poc/POC-03/poll-comparison.md) | POC-03 增补、M1-02、M2-01 | 离线合成核对，真实对比未执行。原 CAP-02/07 的 PASS 不含本次选型。 |
| CAP-01 | 扫码授权 | POC-03, M1-01 | PASS（POC-03 双平台扫码、加密复用、主动撤销与重扫。另见 [M1-01](M1-01/acceptance-20261218.md) 的隔离重登和并发测试，自然到期未实测） |
| CAP-02 | 直播检测 | POC-03, M1-02 | PASS（POC-03 双平台 OFFLINE→LIVE、连续离线 120 秒关场、1 分钟 H.264/AAC 录制，当时周期 30 秒）。[正式监控](../../backend/src/finintel/collection/live_poll.py)正常周期 5 秒，有双平台自然实录，多目标 P95 和完整验收待补 |
| CAP-03 | 5路录制 | POC-01, M1-02 | PASS（POC-01 与 [M1-02](M1-02/completion-audit.md) 五路合成流）。真实并发与资源验收保留 |
| CAP-04 | 断流恢复 | POC-01, M1-02 | PASS（POC-01 linux/arm64 容器重启、强退、源中断和清单恢复）。M1-02 实际场次恢复见[审计](M1-02/completion-audit.md) |
| CAP-05 | ASR分片 | M0-F08（离线样本专项）, POC-04, M1-03 | POC PASS（ADR-048）（真实音频 100 个整片及 1 个尾片返回。本批复核已看稿，独立听写、CER 和金融实体召回待测） |
| CAP-06 | 浏览器播放 | POC-01, M1-02 | PASS（POC-01 MP4、Range 和 Chrome 定位）。[产品回放](M1-02/acceptance.md)有单场证据，新版恢复另验 |
| CAP-07 | 增量发现 | POC-03, M2-01 | PASS（POC-03 内容获取范围：双平台列表/分页/平台 ID，B站视频/分 P 与 ADR-028 动态新版图文，抖音视频/图文/文章均通过真实脱敏证据；产品级持久游标回滚、重复导入和内容更新版本仍由 M2-01 验收） |
| CAP-08 | 指纹 | POC-05, M2-02 | PASS（POC-05 合成标注集：23 组配对；精确自动路径 4/4、0 误归并；重编码/剪辑只进入候选；字幕/图表只复用 ASR；阈值待真实数据评审，Chromaprint 未运行；正式 M2-02 未实现） |
| CAP-09 | 并发归并 | POC-05, M2-02 | PASS（POC-05 临时 PG17：50 组并发发现、25 组确认、20 组拆分；旧引用 100/100 可解析；同音频视觉差异只共享 ASR；正式 M2-02 未实现） |
| CAP-10 | 媒体清理 | M0-F05（离线专项）, M1-05（直播冗余文件回收）, M2-04（完整） | NOT_RUN（M0-F05 有限 tmpfs 写满与恢复已演练。[已删除录制清理](../../backend/src/finintel/live_media_cleanup.py)不覆盖自动回收及完整生命周期） [合成回收验证](M1-05.md) 已执行，正式待验。 |
| CAP-11 | 采集安全 | POC-03 | PASS（平台Storage State作用域、规范直链校验、Chromium受控出口代理、本地HTTP/HTTPS DNS重绑定、凭证脱敏、恶意媒体及403失败关闭通过；既有真实主动撤销通过；短链按ADR-033不支持；linux/amd64 QEMU、当前目标机器和双平台真实浏览器后台网络通过，媒体落盘0；长期压力归CAP-12/M5） |
| CAP-12 | 72小时 | M5-03 | NOT_RUN（POC-01仅合成短时） |
| DB-01 | DDL/迁移 | POC-02, M0-02 | PASS（POC-02 真实 PG17 执行 DDL/扩展与 bridge Alembic；M0-02 完成正式 ORM、分阶段迁移及真实数据库不变量验证） |
| DB-02 | 双平台身份 | M1-01 | PASS_SCOPE（[M1-01](M1-01/acceptance-20261218.md) 临时 PG17 验证同博主双平台、重复账号和归属冲突。[ADR-162](../adr/ADR-162.md) 另验独立录制） |
| DB-03 | 并发归并 | POC-05, M2-02 | PASS（POC-05 专用表/真实 PG17：50 组并发重复候选无错误自动合并；150 个逻辑阶段意图无重复；合并/拆分后旧引用可访问；正式迁移与运行时仍由 M2-02 验收） |
| DB-04 | 版本冲突 | M2-05 | NOT_RUN |
| DB-05 | 转写分片 | M1-03 | [持久分片及幂等](M1-03/persistence.md)已有临时库测试，多进程与实播故障待验 |
| DB-06 | 持久任务 | POC-02, M0-04 | PASS（真实 PG17 + Procrastinate 3.12.0，覆盖 outbox 崩溃窗口、丢失 job 与幂等结果） |
| DB-07 | SSE排序 | M0-04 | PASS（真实 PG17 并发提交、断线重放、游标过期与 epoch reset） |
| DB-08 | 媒体依赖 | M0-F05（离线专项）, M1-05（直播回收专项）, M2-04（完整） | NOT_RUN（正式；M0-F05 离线依赖保护规则已通过） [合成回收验证](M1-05.md) 已执行，正式待验。 |
| DB-09 | 预算并发 | M0-F01, M0-F06（离线专项）, M0-06, M1-06（管理策略专项） | PASS_SCOPE（M0 原日月限额在 PG17 双连接池 50 路验证）。[常规调用取消旧额度](../adr/ADR-179.md)后，M1-06 核对并发登记、独立试用限额与未决费用 |
| DB-10 | 中文检索 | POC-06, M4-01 | PASS_SCOPE（POC-06 真实 PG17/pgvector 1.0、10,000 个真实 BGE 512 维向量与 96 条合成标注查询：RRF Recall@20=1.0、过滤/as-of 泄漏 0、P95=421 ms；HNSW 过滤后召回仅约 0.63，保留精确余弦默认。10万/50万规模、真实内容和正式 M4-01 未测） |
| DB-11 | 备份恢复 | M0-F04（隔离演练）, M5-01 | NOT_RUN（正式；M0-F04 临时数据库备份恢复演练已通过） |
| DB-12 | 安全与运维 | M0-02, M0-03, M2-04 | PASS_SCOPE（ADR-034：角色、密文列、日志和 SQL 注入通过；媒体路径逃逸仍由 SEC-03/M2-04 验证） |
| AI-01 | Provider能力/价格 | POC-04 | POC PASS（ADR-048）（日账单 176 笔 0.54333312 元，三项服务汇总均相符，模拟 429 已测，真实限流按 ADR-045 后续观察，上线前保留 Stage C 质量验收） |
| AI-02 | ASR与校对 | M0-F08（离线样本专项）, POC-04, M1-03 | POC PASS。真实整片 100/100。原盲听组 60 段也已看稿，与辅助组 40 段按 [ADR-048](../adr/ADR-048.md) 等效计入一次技术复核，均不能作独立真值。[报告第 32 节](poc/POC-04/report.md#32-分级验收审计)仅作同源差异诊断。V2/V3 同样本实测 12 段，0 项采纳，离线回放标记 1 处跨片重复，人工确认 12 段 Codex 候选，仅 4 段与 V3 重合。上线前另补 60 段独立真值、CER、实体召回及 100 段校对对照。 |
| AI-03 | OCR/Vision | M0-F08（离线样本专项）, POC-08（未开始）, POC-04, M2-03 | POC PASS（ADR-048）（12 图预读数字 OCR 14/32、Vision 30/32；第二批十图 OCR 两份截断、一份空文本均已离线拦截，Vision 小字有误读，4 图辅助抽检完成，独立双轮读图待做） |
| AI-04 | Prompt编译发布 | M0-06, M3-00, M3-01 | PASS（导入、编译、冻结、发布、回滚、diff 与并发发布防护通过；Prompt IDE、审核和 A/B UI 仍归 M3-01） |
| AI-05 | Schema及语义验证 | M0-06, M3-00, M3-01 | PASS（Runtime 强制 JSON Schema 2020-12、重复键、ref、截止时点、预测和逐字稿 edit 可重放；完整业务评测仍归 M3-01） |
| AI-06 | 时间轴乱序 | M1-04, M3-02 | [增量归约](M1-04/incremental.md)和[迟到修订](M1-04/revision.md)有离线证据，正式乱序及下游场景待验 |
| AI-07 | 工具权限/注入 | POC-07, M3-03 | [POC_PASS](poc/POC-07/assessment.md)（网页正文与权限隔离、注入拒绝和地址检查，正式运行时安全验收留 M3-03） |
| AI-08 | 核验时点 | POC-07, M3-03 | [POC_PASS](poc/POC-07/assessment.md)（真实披露字段抽样及历史时点冲突回归，真实核验质量留 M3-03） |
| AI-09 | 金融数据及计算 | POC-07, M3-03, M3-04 | [POC_PASS](poc/POC-07/assessment.md)（数据口径报告、Decimal、交易窗口与预测规则，正式质量留 M3-03/M3-04） |
| AI-10 | RAG/Embedding | POC-06, M4-01 | POC_PASS（BGE-small-zh-v1.5 固定 MIT 权重、512 维/CLS/归一化/查询前缀、中文四通道 RRF 与模型隔离真实运行通过；80 个真实历史问题、回答忠实度和引用正确性仍待 M4-01/M4-02） |
| AI-11 | 深研恢复取消 | M4-02 | NOT_RUN |
| AI-12 | 预算对账 | M0-06, M1-06（管理策略专项） | PASS（Fake/PG17 已验证 known settle、unknown 持有、禁止盲目重发、显式 usage ledger 对账与 Fake 费用标记；POC-04 已核对真实供应商日汇总，未提供逐笔编号） |
| AI-13 | 5路全链路/迟到日报 | M3-04, M5-03 | NOT_RUN |
| AI-14 | A/B真实评测 | M3-01 | IN_PROGRESS，[M3-01](../history/progress/M3-01.yaml) 已有部分授权对照记录，完整评测待验。单次直接发布不计为 A/B 证据 |
| FLOW-01 | PG/队列迁移 | POC-02, M0-02 | PASS（POC-02 验证空库 PG17、pgvector、pg_trgm 与 Procrastinate schema；M0-02 验证正式 Alembic 和失败恢复流程） |
| FLOW-02 | Outbox故障窗口 | M0-F06（离线专项）, POC-02, M0-04, M1-14 | M0 基线 PASS（T1 前/后、defer 后标记前、job 丢失四窗口）。[M1-14](M1-14.md) 另验运行中补派 |
| FLOW-03 | Lease/Fence | M0-F06（离线专项）, POC-02, M0-04, M1-14 | M0 基线 PASS（真实 Worker SIGKILL、租约过期、旧结果拒绝）。M1-14 另验切换及连续中断 |
| FLOW-04 | 实时隔离 | POC-04, M1-03 | POC PASS（ADR-048）批准的五路本地实时回放 + 真实 ASR 10/10，P95 33.231 秒，缺片 0。故障为离线注入，平台直播未测 |
| FLOW-05 | DAG动态依赖 | M1-04 | NOT_RUN |
| FLOW-06 | 预算/unknown | M0-F01, M0-F06（离线专项）, M0-06, M1-14 | M0 基线 PASS（真实 PG17、Worker SIGKILL/Fence、旧结果拒绝，unknown 不释放且禁止盲重试，人工对账后结算）。M1-14 另验跨阶段复用 |
| FLOW-07 | 暂停取消重跑 | M0-F06（离线专项）, M4-02 | NOT_RUN（正式；M0-F06 取消、重跑限制及未知费用离线回归已通过） |
| FLOW-08 | 定时补跑 | M4-03 | NOT_RUN |
| FLOW-09 | OpenAPI/类型 | M0-05 | PASS（OpenAPI 3.1.1 官方验证、生成类型、真实子集契约测试） |
| FLOW-10 | API幂等及版本 | M2-05 | NOT_RUN |
| FLOW-11 | SSE提交顺序 | M0-04 | PASS（事务反序提交、rollback 无游标洞） |
| FLOW-12 | SSE回放/epoch | M0-04 | PASS（Last-Event-ID、心跳、断线、慢客户端、prune、epoch、cursor ahead、unknown schema 与 Snapshot 水位） |
| FLOW-13 | 媒体Range/HLS | M1-02 | [回放定位](M1-02/acceptance.md)和 [HLS 恢复](../adr/ADR-306.md)已有分项记录，当前版本实播与完整跨片回查待验 |
| FLOW-14 | API安全 | M5-02 | NOT_RUN |
| FLOW-15 | 并发限流公平 | M5-03, M1-14 | 整体验收 NOT_RUN，M1-14 另验持续接单时积压有界追赶 |
| FLOW-16 | 72h及恢复 | M5-03 | NOT_RUN |
| FLOW-17 | 直播房间绑定与取流 | M1-02, M5-04 | [双平台实播](M1-02/completion-audit.md)有分项记录，按[当前监控](contract-status.md)补验身份、绑定、快速发现、回退和拒绝条件 |
| SEC-01 | loopback/Host/CORS | M0-F02, M0-F07（补充专项）, M0-03, M5-02 | PASS_SCOPE（M0-03 loopback、Host、Origin、代理头与网络隔离；生产远程边界仍由 M5-02） |
| SEC-02 | session/CSRF/TLS | M0-F02, M0-F07（补充专项）, M0-03, M5-02 | PASS_SCOPE（Session/CSRF/过期/撤销/限速通过；生产远程 TLS 仍由 M5-02） |
| SEC-03 | 媒体授权/路径 | M2-04, M5-02 | NOT_RUN |
| SEC-04 | 平台授权/沙箱 | M5-02 | NOT_RUN |
| SEC-05 | SSRF/DNS/重定向 | M2-01, M5-02 | NOT_RUN |
| SEC-06 | 工具注入/预算 | M3-03, M5-02 | NOT_RUN |
| SEC-07 | 数据库角色 | M0-02, M5-02 | PASS_SCOPE（owner/app/backup 隔离；平台与供应商专用角色仍由 M5-02） |
| SEC-08 | 备份密钥/恢复 | M0-F04（隔离演练）, M5-01, M5-02 | NOT_RUN（正式；M0-F04 独立密钥及隔离恢复演练已通过） |
| SEC-09 | 秘密扫描/日志脱敏 | M0-03, M5-02 | PASS_SCOPE（Secret、密码和异常脱敏及镜像扫描通过；远程 CI 未运行） |
| SEC-10 | 上游许可/SBOM/漏洞 | POC-00, M0-01, M5-02 | PASS_CURRENT_ARM64；第三方源码复用继续 BLOCKED_REUSE |
| DEP-01 | 环境与锁定镜像 | POC-00, M0-01 | PASS（M0-01 linux/arm64 构建运行与 digest）；amd64 由 DEP-05 |
| DEP-02 | Compose 假服务启动与健康 | M0-03 | PASS（空卷启动、健康、migrate/recover 分别失败阻断） |
| DEP-03 | 文件/密钥权限及网络 | M0-03 | PASS（非root、只读根、网络、Secret，以及 stop/start 和强制重建后的数据保留） |
| DEP-04 | 升级/恢复/停机演练 | M5-01 | NOT_RUN |
| DEP-05 | AMD64及ARM64构建 | M5-03 | NOT_RUN（POC-01仅实际运行linux/arm64） |
| DEP-06 | 5路/72h资源与性能 | M5-03 | NOT_RUN（含Spool长期背压、磁盘写满） |
| DEP-07 | 最终发布核对 | M5-04 | NOT_RUN |
| QUEUE-01 | Procrastinate可靠执行/并发/事务/恢复；失败走ADR评估备选 | POC-02 | PASS（Procrastinate 3.12.0 真实 Worker 覆盖队列隔离、并发、优先级、持久延期、heartbeat、事务投递、崩溃恢复和旧结果拒绝；业务 lease/fence/Outbox 仍由产品运行时执行） |
| EMBED-01 | BGE-small-zh-v1.5候选评测，词汇/数字/CPU/版本/检索召回 | POC-06 | PASS（固定提交与权重 SHA；10,000 条 4 线程 CPU 编码 35.620 s、280.743 chunk/s；查询编码 P95 6.995 ms；精确代码 Recall@10=1.0、混合 Recall@20=1.0；合成数据范围，正式模型锁定待 M4-01） |

POC-01/CAP-03/04/06 的通过范围仅为合成媒体及 linux/arm64 容器，不代表真实平台协议、AMD64、磁盘写满、Spool 长期背压或 72 小时验证通过。

## POC-08 视频与直播音画联合分析

NOT_RUN。[验证计划](poc/POC-08/plan.md) 按 AVAT-01～04 验证关键帧覆盖、数字与关联准确率、成本和录制隔离。POC-04 单图结果和 POC-05 复用结果不能代替本项。产品集成另见[追踪表](traceability.md)。
