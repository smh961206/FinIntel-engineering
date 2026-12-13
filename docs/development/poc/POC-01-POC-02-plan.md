# POC-01 与 POC-02 执行计划

两者都依赖已完成的 POC-00，可按同一基线并行；POC-03 及所有真实平台/付费验证仍须单独授权。

## POC-01 本地合成流录制与断流

关联验收：CAP-03、CAP-04、CAP-06、AT-002、AT-003。审批类型为 offline。

1. 建立本地合成源 fixture：使用 FFmpeg `lavfi` 生成 5 个可辨识的 `testsrc2 + sine` 输入，通过本机 RTMP 或受控 HTTP-FLV/HLS 分发，不访问任何平台。记录生成参数、seed、分辨率、码率、帧率和 fixture hash。
2. 建立 RecorderSupervisor 最小原型：参数数组执行 FFmpeg，独立进程组，短事务写 run/segment 状态，采集真实 PTS/FFprobe 时长，不伪造时间戳。
3. 验证分段：目标 60 秒、关键帧边界封存 MKV，同时验证 30 秒 PCM 音频旁路；记录封片延迟、音频样本数与 session/run 映射。
4. 验证 5 路并发：5 路同时启动，人为制造 1 路 AI/后处理阻塞，确认录制不受影响；记录 CPU、RSS、磁盘写入、丢帧/缺失区间。
5. 验证故障恢复：在断流、SIGKILL FFmpeg、SIGKILL Supervisor、容器重启四类场景中重启，核对 PID/进程组、孤儿文件、重复录制、gap、尾片和清单补偿。
6. 验证播放：为已封存样本生成兼容 H.264/AAC 的派生 HLS 或受控 Range 样本，在本机 Chromium 检查播放、seek 和已知断流区间映射。
7. 证据输出：fixture、原始 ffprobe JSON、逐片时长/hash、进程事件时间线、恢复前后数据库/文件断言、资源快照和浏览器证据。未通过项不得用桌面播放器结果代替。

进入 POC-02/后续 M1 的门槛：5 路样本、断流恢复、真实文件/时长映射和受控回放均有证据；若 FFmpeg 多输出不能隔离音频阻塞，须按已批准架构改用独立分片补提取方案并记录。

## POC-02 PG17、Procrastinate 与事务一致性

关联验收：QUEUE-01、DB-01、DB-06、FLOW-01、FLOW-02、FLOW-03。审批类型为 offline。

1. 固定测试镜像：校验 `pgvector/pgvector:pg17` 的 amd64/arm64 digest，临时卷启动真实 PG17；安装/确认 `vector`、`pg_trgm`，记录 server/extension/client 版本。
2. 建立最小测试 schema：在临时库执行基线 DDL 的受控切片和后续 Alembic 等价迁移，不用 SQLite mock，不直接在正式库执行原始 DDL。
3. 数据库角色：建立 owner、app、backup 三类最小权限角色，验证 app 不能 DDL/extension/admin，backup 只读，migrate 一次性进程退出后不常驻。
4. Procrastinate 能力：验证真实 worker 多进程认领、heartbeat、重试、进程 kill/restart、调度持久化、优先级/并发池；任一核心门槛失败走 ADR 评审备选，不静默换框架。
5. Outbox 至少一次：注入提交前、提交后投递前、投递后确认前三个故障窗口；验证业务事务原子性、重复投递可幂等处理、未知外部副作用不自动重放。
6. Lease/Fence：模拟旧 worker 恢复后晚到回写，断言单调 fence 拒绝旧写入；验证 Task/Attempt 为权威，Procrastinate 只作执行器。
7. SSE 提交顺序：至少验证多个事务反序提交、rollback、同事务多事件，确认 cursor 在提交最后分配且不跳过已提交事件。
8. 清理：使用 `docker compose stop`/专用临时测试清理，不执行 `down -v` 于非测试数据。报告迁移、回滚/恢复影响、资源与未测项。

进入 M0 数据库/队列工作的门槛：真实 PG17 DDL/extension、角色权限、Procrastinate 恢复、Outbox 故障窗口和 fence 均有可复现证据；任何 mock-only 结果必须保持 blocked，不能转换为 passed。

## 共同约束

- 仅使用仓库内 fixture、临时目录、本地 loopback 和 disposable 数据库。
- 不读取真实 Cookie/API Key，不调用真实平台、付费 API、搜索或金融数据。
- 所有时间使用 aware UTC，业务展示使用 Asia/Shanghai；金额使用 Decimal。
- 不新增 Redis、K8s、对象存储或未批准模型。
- 不复制三个参考仓库的数据库、前端或平台写操作代码。
- 每项测试保留命令、退出码、环境、样本数、实际结果、限制、清理步骤和未测事项。
