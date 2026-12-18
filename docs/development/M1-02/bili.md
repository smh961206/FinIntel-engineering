# M1-02 · B 站房间状态与授权租约的离线核验

2026-12-17。参照 [ADR-025](../../adr/ADR-025.md)、[ADR-026](../../adr/ADR-026.md)、[取流守卫](../../architecture/live-room-binding-v2.md) 和 [AT-044](../../product/PRD.md)，仅覆盖监控阶段。

[单次轮询](../../../backend/src/finintel/recording/bili.py)接收已启用且绑定已核验的 B 站账号快照，复用 PlatformSessions，在调用前核对当前凭证与租约，在响应后复核租约。合成适配器只模拟授权 BrowserContext.request 的 getRoomPlayInfo 响应。目标 UID 和标准房间号必须同时匹配，隐藏、锁定、加密标志均须明确为假。未通过时保留 UNKNOWN，不更新绑定。平台返回 -101 时使当前租约失效。

仅状态 1 表示 LIVE，0 和 2 表示 OFFLINE。BiliPoll.apply 交给既有 Session 处理明确下播的 120 秒窗口。开播时仍须独立提供已匹配的场次，房间号不能证明同一场次。LIVE 不代表媒体可用，禁止据此直接启动录制。

[账号轮询入口](../../../backend/src/finintel/recording/monitor.py)在请求前筛选活跃且未归档的博主、启用监控且房间绑定已核验的账号。请求期间释放数据库连接。响应后以新查询核对账号、博主、UID、房间和绑定修订号。停用、换绑或修订后返回 UNKNOWN。结果只表示该次快照，后续写入和取流仍须独立复核。

[临时数据库测试](../../../backend/tests/integration/test_bili_monitor.py)使用单连接池、真实租约逻辑、替身凭证存储和合成响应，在等待期间修改绑定修订号和博主状态。执行结果见[并行记录](../M1-parallel.md)。

## 验证与限制

在 backend 目录针对 src/finintel/recording/bili.py 与 tests/test_recording_bili.py 运行 `.venv/bin/ruff check`、`.venv/bin/ruff format --check` 和 `.venv/bin/mypy`，退出 0。`.venv/bin/pytest -q tests/test_recording_bili.py --tb=short` 退出 0，16 项通过，覆盖场次匹配、异常响应中断下播计时、错误归属、访问受限、请求前后凭证变化和授权失效。

未修改授权出口。当前正式网关尚未允许该直播接口，未连接平台或浏览器，未核查实际媒体候选、会话身份、启动前授权或录制。正式接入须按仓库规则另行审核。无迁移和对外 API，回退时同步撤下轮询入口与调用方。
