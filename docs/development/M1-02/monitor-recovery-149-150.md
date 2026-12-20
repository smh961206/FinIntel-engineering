# M1-02 双平台直播监控恢复发布复核

2026-12-20，北京时间。用户批准提交和部署 [ADR-149](../../adr/ADR-149.md)、[ADR-150](../../adr/ADR-150.md)，代码提交 `35a6c59`。

## 提交和验证

- 从当时 HEAD 构造隔离候选，精确选择 21 个监控专项代码、测试和文档文件，排除并行录制诊断及其他规划修改。六组联合测试 `python -m pytest -q -p no:cacheprovider tests/test_identity_recovery.py tests/test_recording_read.py tests/test_auto_capture.py tests/test_douyin_direct.py tests/test_douyin_offline.py tests/test_douyin_discovery_retries.py --tb=short` 292 通过、无排除，退出 0。Ruff 检查与格式、mypy 源程序及相关类型严谨测试文件通过。实际提交树与该候选文件一致。
- 独立临时 PG17 17.12，CPU 限额 1。迁移、队列及角色检查通过，两个平台 `test_direct_transport_polls_live_and_offline_while_identity_is_unknown` 和 `test_transient_poll_failure_persists_shared_fast_retry_and_respects_rate_limit` 共 4 通过、14 未选择，退出 0。未连接真实平台进行测试。

## 分服务发布

发布目录 `data/releases/monitor-recovery-35a6c59`，基于两个服务原 `continuity148-4608c51` 只读源码快照，各自覆盖此次提交的 6 个 Collector 文件、1 个 API 文件。Compose 现有配置哈希与运行容器一致，候选仅改变各自 `/app/src:ro` 挂载。当前运行镜像在 `--network none --read-only --cpus 1` 中导入新版模块成功。使用 `docker compose -p finintel-demo … up -d --no-deps --no-build --pull never --wait --wait-timeout 95` 逐服务发布，均退出 0。

- Collector 首次最终门禁发现奇点财情 B 站监控 `UNKNOWN`，停止部署步骤，未发出重启命令。等待自然恢复后再检查，仅申明辉抖音指定房间的 `UNKNOWN` 游标和 `ACTIVE` 会话，使用仓库唯一豁免，21:22:33 启动新 Collector `c3a25ddb847f`。
- API 的导入检查和部署门禁仅发现申明辉抖音指定房间 `SUSPECT_END` 会话，使用同一豁免，21:23:37 启动 API `2ca82926e771`。
- 两服务健康，容器内全部对应源码和提交逐字节一致。其余五个服务仍为原实例，七服务均健康。无数据库迁移、无 Web 资源更新。

## 正式只读复核

新版 Role.API 只读事务调用 `monitor_page`，21:23:55 已返回三个账号成功观测、均为 OFFLINE 且原因为空。21:24:09 再读取正式游标与活动凭证元数据，两平台授权均 VALID、三个游标错误计数均 0，传输租约观测证明均匹配当前凭证。

| 平台 | 档案 | 最近成功时间 | 下次轮询间隔 |
| --- | --- | --- | --- |
| B 站 | 奇点财情 | 21:24:01.617 | 5 秒 |
| 抖音 | 李大霄 | 21:24:08.043 | 5 秒 |
| 抖音 | 申明辉 | 21:24:09.032 | 5 秒 |

Collector 安全日志真实记录李大霄于 21:24:02.269 出现 `OFFLINE_UNCONFIRMED`，21:24:08.043 的游标重新确认为 OFFLINE，约 5.77 秒；最初也曾有 `NAV_TIMEOUT`。现有游标会覆盖上一次成功时间，不能据此精确还原重部署后的首次请求延迟。B 站备用入口自然触发、临时身份 UNKNOWN 期间双平台成功投影、双平台真实长稳以及开播与录制连续性仍待观察。M1-02 保持进行中。

21:26 后并行录制诊断任务 `d0ca9c1` 发布了后继组合快照 `diagnostic-errors-d0ca9c1`。再次通过容器内逐文件对比确认本次 6 个 Collector、1 个 API 文件完整匹配 `35a6c59`。七个服务仍健康，Role.API 只读监控列表显示奇点财情 B 站 21:26:20.568 和李大霄抖音 21:26:15.437 均为 OFFLINE、无异常原因。此时当前监控列表包含这两位账号；以实际监控开关为准。当前组合发布发生后，回滚需保留并行诊断发布的其他源码变更，不能直接覆盖组合快照。

## 回滚

通过同样录制保护门禁，逐服务恢复 `data/releases/continuity148-4608c51/collector-src` 与 `api-src` 对应挂载。无需恢复数据库、凭证或媒体。保留 `data/releases/monitor-recovery-35a6c59` 中的目标配置与门禁记录。
