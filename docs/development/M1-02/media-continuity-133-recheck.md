# ADR-133 双平台媒体失新恢复与片内缺口复验

2026-12-20，任务 M1-02。依据[抖音真实长场](douyin-long-live-20261220-1228.md)及用户确认的网络或直播异常，优化开播发现时效、持续采集中的媒体失新、同场恢复及缺口展示。对照 DouyinLiveRecorder 固定提交的 `main.py` 超时与重连，沿用 FinIntel 的首方身份、凭证、媒体出口及录制租约与原始输入证据。

## 离线和故障注入证据

| 命令与范围 | 结果 |
| --- | --- |
| 后端全量非集成 `pytest -q -m 'not integration' --deselect=tests/test_bili_trial.py::test_bili_auto_serial_connections` | 891 项通过；另一个 Unix 套接字专项受控独立执行 1 项通过。 |
| `bash scripts/test_m1_pipeline.sh` | 临时 PG17 159 项通过，142.82 秒，退出 0。 |
| `PYTEST_ADDOPTS='-k open_flv_stall_releases_egress_and_recovers_same_recording' bash scripts/test_m1_pipeline.sh` | B站和抖音各一个连接保持打开、实际媒体失新场景，2 项通过，3.52 秒，退出 0；确认旧出口被取消、同一运行只重新连接一次、原始媒体缺口持久化并出现在回放索引。 |
| `bash -c "$(head -n 73 scripts/test_m101_db.sh)" "$PWD/scripts/test_m101_db.sh"` | 临时 PG17 15 项通过，9.60 秒。涵盖首次房间绑定及原房间离线时自动解析新长期房间。脚本早期版本的末尾迁移断言不在此次运行范围。 |
| `pnpm test --maxWorkers=1` | 20 个测试文件、286 项通过。最终 `Playback.archiveHls.test.tsx` 3 项通过，片内缺口提示及保留可读媒体。 |
| Ruff、mypy、TypeScript、相关 ESLint、生成 API 检查 | 均通过。独立构建 Vite 退出 0。 |
| 三个目标镜像构建 | `finintel-backend:adr133-continuity`、`finintel-collector:adr133-continuity`、`finintel-playback-api:adr133-continuity` 均构建成功。专用回放 API 候选断网只读核验真实长场及 FFmpeg/FFprobe，输出 `CANDIDATE_REAL_MEDIA_GAP_SCAN_AND_PLAYBACK_TOOLS_PASS`。 |

## 历史真实数据复验

同一实际长场原件、11 个已封存 MKV 原样保留，包级扫描确认三段双轨未覆盖的区间，精确采用包持续时间后的未覆盖范围（区别于相邻 PTS 差值）：

| 起始（毫秒） | 结束（毫秒） | 双轨缺口（毫秒） |
| ---: | ---: | ---: |
| 482050 | 482875 | 825 |
| 486505 | 505865 | 19360 |
| 512025 | 517774 | 5749 |

总双轨缺口 25934 毫秒。用户此前确认该时段网络或直播异常。真实历史最初接收包内容不变；补登记仅记录可验证的原始媒体缺口，不能证明或恢复未接收到的实际画面。

真实平台下一轮开播、现场网络故障恢复、首尾完整覆盖、双平台连续长场和五路 72 小时仍保留验收。无数据库迁移和新增依赖。

## 增量发布与实际历史复验

- 隔离源码及 Web 快照 `data/releases/continuity133`。逐项核对实际 Compose 仅变更目标镜像及源码挂载，出口首次门禁为空，更新至 `a1727cdc55e4`。出口更新后申明辉抖音唯一游标暂时 UNKNOWN，按本次更谨慎的发布检查暂缓 Collector，未使用豁免；重新只读观察后为空，再更新 Collector `4e30e649e111`、专用回放 API `b33090b8926d` 及 Web 静态入口。后续三次门禁均为空，仅更新三个目标服务，七服务均健康，其余服务未重启。每个目标的 15 个变更源码 SHA-256 与工作区一致；FFmpeg/FFprobe 均为 6.1.1，后端实际 enter/status HTTP/2，13:07:50 与 13:10:34 抖音空闲监控 OFFLINE、错误 0，以 5 秒安排下一检查。
- 在运行 API 执行 `python -m finintel.recording.media_gap_audit 60ec4e63-d3c9-489c-96b2-eb474aa713c8` 只读预览，3 处缺口与候选扫描一致；再次保护门禁为空后追加 `--apply` 两次，均退出 0，数据库仅三条 `MEDIA_DISCONTINUITY / PTS` 及一次 `recording.media_gap_audit` 审计。原视频、原始 FLV 和原最终清单不改写，`media_gap_validation=VERIFIED`。
- 在实际 API 执行正式 `archive_check`，长场输出 `封存验收通过 1 次 11 片 633081 ms`、`已登记原始媒体缺口（毫秒） [(482050, 482875), (486505, 505865), (512025, 517774)]`，继续保留历史归档时长。顺手复验 12:01 旧短场时因媒体已释放、数据库文件状态 `deleted` 而检查失败；只读审计显示本地用户在此前 12:27:54～55 已执行删除录像记录和文件，无可复验原件，未执行恢复或删除。
- 真实已登录 Chrome 刷新上次长场，顶部仍显示已结束、00:10:33，录像 720×1280；回放区显示“媒体缺口 3 处”，展开三个精确区间，定位 00:08:06.505 显示原始媒体断流和“跳过缺口”，点击后成功继续实际视频解码，`readyState=4`。第三段缺口同样标注。用户原件没有被重新编码或重写。
- 真实新直播尚未开始，下一轮需验证实际平台开播时延和异常时恢复。以上离线/历史实际验收与后续实时验收分别保留。
