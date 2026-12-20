# ADR-131 抖音直播发现复验

## 真实失败证据

2026-12-20 北京时间约 11:29—11:34，用户再次启动抖音直播并于 11:31 确认仍在直播。监控曾记录 `NAV_TIMEOUT`、`ENTER_NOT_LIVE`、`ROOM_UNAVAILABLE`、`ENTER_NOT_SENT`，后续错误显示 OFFLINE。整个窗口未新建场次和录制运行，WebUI 没有该场录像详情。实际下播后复核仍无该场数据。本次无法量化开播时间，用户未记录实际开播成功时间。

只读核对实际绑定，申明辉抖音的 `web_rid=15600057606`、来源 `DOUYIN_PROFILE`、状态 `VERIFIED`、版本 23。长期房间由既有数字 UID 状态及官方 reflow 自动解析。参考项目同样可从当次房间与主播 `sec_uid` 取得 `owner.web_rid`，长期房间的官方 web/enter 使用 HTTP/2。修改保留原有自动发现及身份复核路径，结合参考项目的房间快速发现语义，区分 LIVE 与媒体候选是否已就绪。

## 测试证据

| 范围 | 实际结果 |
| --- | --- |
| `pytest -q tests/test_auto_capture.py tests/test_auth_gateway.py tests/test_douyin_http.py tests/test_douyin_direct.py` | 203 项通过，退出 0。含 HTTP/2 帧协商、地址固定、未确认离线和媒体未发布的 LIVE。 |
| `pytest -q -m 'not integration'` | 886 项通过，1 项本机 Unix 套接字被沙箱拒绝，209 项未选。对唯一失败 `tests/test_bili_trial.py::test_bili_auto_serial_connections` 受控独立执行通过，退出 0。 |
| `bash scripts/test_m1_pipeline.sh` | 临时 PG17，157 项通过，135.00 秒，退出 0。 |
| `bash -c "$(head -n 73 scripts/test_m101_db.sh)" "$PWD/scripts/test_m101_db.sh"` | 临时 PG17，15 项通过，9.78 秒，退出 0。覆盖旧长期房间明确离线时，数字 UID 联动 reflow 从 220 更新到 221 并正确持久化新场次 112。首次参数化测试因测试身份重复失败，改为独立测试账号后通过。跳过脚本末尾早期数据库版本断言。 |
| Ruff、mypy | 变更源码定向通过，退出 0。 |
| `docker build --target runtime -t finintel-backend:adr131-http2 -f deploy/docker/backend.Dockerfile .` | 退出 0。 |
| `docker build --target collector -t finintel-collector:adr131-http2 -f deploy/docker/backend.Dockerfile .` | 退出 0。 |

真实平台整场录像仍须重新开播、持续录制、自然下播并验证原始输入和回放。此次没有新增真实平台录像证据。无数据库迁移。

## 增量发布及真实空闲轮询

- 隔离发布快照 `data/releases/dlr131-http2`。实际 Compose 两次仅变更必要目标的镜像和源码挂载。两次部署前分别查询保护会话、监控游标、未结束运行及有效租约，结果均为空，未使用申明辉豁免。
- `auth-egress` 更新为 `85c21a8a5d1b`，随后 `collector` 更新为 `271a46705532`、`api` 更新为 `25026e6dc666`，七服务均健康；DB、Web、Scheduler、Worker 未重启。三个目标内部均为 httpcore 1.0.9、h2 4.4.1，六个变更源码的 SHA-256 与仓库一致。
- 正常监控产生的真实日志确认 `enter`、`status` 均协商 HTTP/2。北京时间 12:00:28.036、12:00:34.129、12:00:40.183 连续三个有效轮询结果为 OFFLINE，诊断为空、错误数 0；每次安排下一轮在 5 秒后，实际完成时间间隔约 6 秒。已核验长期房间来源及版本保持一致。
- 回滚需重新执行保护门禁，使用旧镜像和旧源码快照恢复目标服务。真实直播开播至下播仍待用户复测。
