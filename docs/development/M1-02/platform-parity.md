# 双平台直播监控节奏与录制生命周期统一

2026-12-20 用户要求 B 站循环监控间隔和从发现到结束的完整录制与抖音保持一致。设计见 [ADR-123](../../adr/ADR-123.md)，提交 `170820c`、`2416b5b`、`91124d3`。

## 统一前后

| 业务环节 | 修改前 | 统一后 |
| --- | --- | --- |
| 正常监控周期 | 抖音 5 秒，B 站 30 秒 | 两平台均 5 秒，多账号继续串行单飞、按到期时间分配。 |
| 临时错误退避 | 抖音以 5 秒为基数和低频探测；B 站以 30 秒为基数，临时读取故障四次后暂停 | 两平台共用四个固定临时类别、5 秒退避基数和四次后的 15 分钟低频探测；未知、格式、绑定、权限等仍暂停。 |
| 429 / 本人验证 | 平台适配和共享租约已有冷却/暂停 | 保留；固定 HTTP 映射不接管 429、`-412/-509`、本人验证或权限拒绝。 |
| 自动录制 | 两平台已共用 `AutoRecorder`、`BiliTrial`、滚动、换线、封存和回放；抖音复用监控响应，B 站首开重复请求取流接口 | 保持共用；B 站预检固定临时故障进入同一 `NETWORK` 热重试；监控通过门禁的官方取流响应只在内存交接同场录制，录制侧仍执行全部门禁且不重复请求。 |
| 录制开始状态 | 运行进入 `RECORDING` 后不提交更新事件，详情从 `STARTING` 起每 30 秒读取 | 进入 `RECORDING` 同一事务提交 `live.recording.updated`；详情对 `STARTING`、`RECORDING` 均按 5 秒读取兜底。 |
| B 站可选标题 | 首次发现 LIVE 无标题时同步再请求房间信息，最长阻塞 5 秒才建场开录 | 首次 LIVE 立即交接建场开录；后续确认场次 ACTIVE 且存在未结束的 STARTING/RECORDING 运行后才补标题并更新页面。普通失败不回退 LIVE；限流/验证仍交统一暂停但独立录制继续。 |

两平台仍保留必要的协议差异：抖音已核验绑定使用固定 `web/enter` 和其直连只读租约，B 站使用标准房间 `getRoomPlayInfo` 与普通授权会话。统一的是业务节奏、恢复边界、连续录制链和界面事实，不能因此混用平台凭据或接口。

## 验证

- 最终后端非集成全量 832 项通过；前端单 Worker 全量 20 个文件 281 项通过；`bash scripts/test_m1_pipeline.sh` 临时 PG17 完整集成 131 项通过；`test_auto_capture.py` 132 项通过。
- 定向自动录制、抖音直连与 B 站录制 171 项，直播详情 39 项通过。Ruff、格式、mypy、TypeScript、ESLint、Prettier、生产构建退出 0。
- 临时 PG17 对 B 站和抖音正常自动录制均断言：开始真实媒体后提交 `live.recording.updated`，状态序列为 `RECORDING → STOPPED`。B 站无媒体预检固定临时故障进入同一热重试；任意未知正文、权限拒绝和永久状态不重试。
- 最终补充的 `monitor_bili_hint` 集成场景把监控取得的 B 站响应交给同场自动录制：`read.await_count=0`、一次成功取流并封存真实合成媒体片段；监控单测确认 `source_kind=bili_play_info`、响应只在内存且含媒体地址的内容不进入 `repr`。
- 标题去阻塞后最终后端非集成全量 **840 项**、临时 PG17 **131 项**通过。新增单测验证首次无标题 LIVE 或无 STARTING/RECORDING 运行不调用第二个房间接口，第二次已有 ACTIVE 场次及运行后才补取标题；临时 PG17 账号绑定/标题测试 **12 项**通过，脚本在测试后的既有超级用户权限检查处退出 1，未把该脚本整体宣称为通过。

## 发布后核对

- 发布目录 `data/releases/parity123-j4FnCN`。以 `fastenter122-voYtMB` 的 Collector 快照为基线替换 `auth/browser.py`、`auth/douyin_direct.py`、`auth/poll_errors.py`、`collection/live_poll.py`、`recording/bili_trial.py`、`recording/lease.py`、`recording/retry.py`，导入检查与 Compose 配置通过。
- 生产 Web 挂载 `apps/web/dist`。新入口 SHA-256 `922f9f24c9fb91bfd14117ec08f174b7bbbc5dc7320fd040db650b671edf81fc`、主 JS `036745caa5747cc99454755cb7dfaf6a164a541871c33159fc8d182ab32f2f9d`；8080 实际入口和主 JS 与本机构建及发布副本一致。Web 容器保持原实例。
- 部署前后保护门禁均为 `protected_nonexempt=0`、`exempt=0`、`total=0`。仅重建 Collector，`1abee426e8de → 3149b8ad7668`，健康且重启次数 0；API、DB、Worker、Scheduler、Web、授权出口实例均未变，七个服务健康。Collector 容器内七个文件摘要与发布/提交文件一致，无迁移。
- 新 Collector 启动于 07:23:54。B 站旧实例遗留的下一次计划 07:24:16 首次执行后，新写入计划恢复 5 秒：`last_success_at=07:24:23.063`、`next_poll_at=07:24:28.063`，随后实际成功于 07:24:29.012、下一轮 07:24:34.012。游标 `OFFLINE / OFFLINE`、错误 0、授权 `VALID`。
- 申明辉抖音监控仍是用户设置的关闭状态，未擅自启用。代码和临时 PG17 已验证两平台同规则；真实新场仍需核对 B 站按 5 秒发现、临时故障恢复、自动弹出页立即从“启动中”更新为“录制中”。发布前 B 站真实整场从发现后 28 毫秒开录到 4 片 223,481 毫秒封存、回放的历史证据见 [B 站自然直播复测](bili-live-20261220.md)，不冒充新版本自然开播已验收。
- 最终交接发布 `data/releases/handoff124-ECSRd2`，在 `parity123-j4FnCN` 上只叠加 `collection/rooms.py`、`collection/live_poll.py`、`recording/automatic.py`、`recording/bili_trial.py`，提交为 `2416b5b`。Collector `3149b8ad7668 → 1f8679bdc479`，健康且重启次数 0；其余六个实例未变，七个服务健康。容器内 `rooms.py`、`live_poll.py`、`automatic.py`、`bili_trial.py` 摘要分别为 `aaf15bfc784e…`、`03bec22cf554…`、`ed9c69d18903…`、`a94ef07b4988…`，与提交文件一致。
- 最终实例启动于 07:28:58，07:29:03.686 已成功完成 B 站轮询，下一轮计划 07:29:08.686；游标 `OFFLINE / OFFLINE`、周期 5 秒、错误 0、授权 `VALID`。无数据库迁移，Web 仍为前述新构建。
- 最终标题去阻塞提交 `91124d3` 随并发主线修复 `data/releases/parityfix125-jIx7hk` 上线，最终 Collector `bf48d1902b91`，健康且重启次数 0，挂载该发布源码。容器内 `collection/live_poll.py` SHA-256 `c22816252301…` 与提交及候选快照 `titlelag125b-nd94DF` 一致。最终七个常驻服务均健康，无迁移。
- 最终实例 07:49:00 启动，发布后抖音监控按 5 秒成功检查：`last_success_at=07:49:21.922`、`next_poll_at=07:49:26.922`，`OFFLINE/OFFLINE`、错误 0、授权 `VALID`；B 站保持用户关闭状态。至此已知的本地首开阻塞、重复请求、错误退避、状态同步和连续录制链差异均已处理；真实新场验收仍待自然开播。

## 风险与回滚

B 站正常状态请求频率约为原来的 6 倍，响应交接消除了首开时一次重复取流，但正常轮询频率仍提高；应继续观察官方限频反馈与游标错误。429、`-412/-509` 继续冷却，不增加短重试预算；身份验证失败继续暂停。无迁移，回滚只恢复上一版 Collector 源码和 Web 静态入口，保留运行、媒体、缺口与审计。
