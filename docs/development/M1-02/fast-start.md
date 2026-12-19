# 抖音真实开播后的快速确认与取流

2026-12-19。范围是 M1-02 从用户实际开播到首份媒体的等待。设计见 [ADR-120](../../adr/ADR-120.md)。

## 延迟复盘

- 22:57:15 最近一次成功检查为 OFFLINE，下一轮安排在 22:57:45。
- 22:57:45 的检查开始后，日志出现直接 reflow `business` 重试和回退；22:58:01 身份页 `no_response` 重试；22:58:19 才完成确认并写入新场 `38bfb067`。
- 发现写入后创建录制运行只用 0.52 秒，且最终连续封存 306,296 毫秒，但真实开播到检测之间的最多30秒轮询与34秒确认链没有被这段指标覆盖。
- 参考 DouyinLiveRecorder 的目标是拿到可播放直播数据后直接持续录制；不能沿用其固定凭证或绕过平台验证，但应移除已绑定账号不必要的 reflow/身份页等待。

## 修复

- 抖音监控周期改为5秒，错误退避以5秒为基数；429 冷却、本人验证、PAUSED 和共享限流保持。
- 数字 UID 已确认 LIVE 且账号长期 `web_rid` 已 VERIFIED 时，直接调用固定官方 `web/enter`，在同一次响应中完成主播、当次房间、长期房间、访问限制和 AVC 候选核验。
- 成功响应只在内存中交接给同场自动录制；录制侧重新执行全部当前守卫，不再调用第二次 reflow/enter。失败仍回退原 reflow。

## 验证

| 项目 | 结果 |
| --- | --- |
| 后端非集成全量 | 792 项通过 |
| 完整临时 PG17 | 130 项通过 |
| 快速 enter 监控单测 | 已核验账号不等待 reflow，Observation 含正确主播、场次、绑定、标题及内存响应 |
| enter 响应交接集成 | 不再次调用 reflow 或 enter，直接通过媒体门禁并封存 |
| Ruff、格式、mypy | 四个变更源文件通过 |

回退只恢复上一版 Collector；无迁移，原运行、媒体和审计保留。下一场真实开播需记录用户实际开播时间、5秒周期检查、建场、运行和首份媒体时间；5秒轮询仍是上限，不是零延迟保证。

## 发布核对

- 发布目录 `data/releases/faststart120-th9v0c_u`，以 capture119 Collector 为基线仅替换 `collection/rooms.py`、`collection/live_poll.py`、`recording/automatic.py`、`recording/bili_trial.py`。
- 部署前只读门禁为 `protected_nonexempt=0`、`exempt=0`、`total=0`。只重建 Collector，实例 `369690dde1ac` 更新为 `ff8046088b69`，健康且重启次数 0；API、DB、Worker、Scheduler、Web、授权出口均未重建，七个服务健康。
- 容器内四个文件摘要与提交一致，无迁移。上一场已关闭且无有效租约；申明辉抖音监控保持开启并处于 OFFLINE。真实开播时刻到首份媒体的收益仍待下一场实测。

## 2026-12-19 23:14 真实开播复测

- 5 秒监控周期生效，23:14:05 的周期进入确认；本次快速 `enter` 未命中后回退 reflow，23:14:08.621 建场，23:14:08.652 创建运行，确认链约 3 秒，未再出现上一版的 34 秒身份阻塞。
- 快速 enter 直接成功分支仍未在自然场命中，因此本项继续保留 `in_progress`。
- 同一运行在开播后真实发生一次上游换线并成功续接，记录 238 毫秒跨度；自然结束附近暴露的另一时间边界由 ADR-121 修复并从已关闭 TS 恢复，最终 4 片归档通过。

### 仍未完成：enter 未命中原因与同轮复验

23:14:05 进入检查后，日志只有“直播监控 enter 快速确认未命中，回退 reflow”，没有具体原因。直连 reflow 随后在 23:14:05.895 返回业务拒绝，回退路径到 23:14:08.161 仍未完成；最终 23:14:08.621 建场、23:14:08.652 创建唯一运行。3 秒确认仍会漏掉已经开播的内容，不能以 `detected_at` 后启动快掩盖。

核对实现后发现旧代码只尝试一次 enter，且捕获 `OSError` 时没有区分异常类型；`Limited` 与 `VerificationStopped` 也都继承 `OSError`，若直接套用短重试会把 429 或本人验证错误降级成普通未命中，再回退另一个平台请求。

ADR-122 的实现边界：

- 已由数字 UID 状态确认同一 LIVE 场次后，快速 enter 对固定瞬时可恢复分类在当前检查内最多请求三次，重试前分别等待 0.25 秒、0.5 秒；耗尽仍走原 reflow。复验仍经当前租约、凭据和目标守卫，不改变下一次 5 秒轮询计划。
- `PreflightBlocked` 只在 `ENTER_RECOVERABLE` 内重试；`EnterUnavailable` 只在属于已批准瞬时分类时重试。`ROOM_UNAVAILABLE`、`ENTER_STREAM_MISSING`、`FLV_UNAVAILABLE`、`ENTER_HEVC_ONLY`、主播/房间/绑定冲突、访问限制、拒绝、无效格式与不匹配均只尝试一次。任意原始 `OSError`、`ValueError` 不重试。
- `Limited`、`VerificationStopped` 在 enter 捕获层原样上抛到 `poll` 的统一限流冷却与本人验证暂停，不短睡重试、不回退 reflow。`SessionBlocked` 沿原路径传播。
- 瞬时未命中记录固定 reason 和重试序号；最终未命中记录固定 reason 再回退。任意 `OSError` 只输出类型名，`ValueError` 输出 `INVALID_RESPONSE`，地址、令牌、异常正文和响应内容都不进入日志。

| 验证项 | 实际结果 |
| --- | --- |
| 定向快速 enter 场景 | 12 项通过；覆盖第三次成功、两次重试耗尽、永久分类不重试、日志脱敏、429 与本人验证上抛 |
| 自动录制单测文件 | `test_auto_capture.py` 113 项通过 |
| 后端非集成全量 | 813 项全部通过：沙箱内全量 812 项通过，唯一临时 Unix 套接字权限用例在受控环境单独复跑通过 |
| 临时 PG17 集成 | `bash scripts/test_m1_pipeline.sh` 130 项通过，退出 0 |
| 静态检查 | 两个变更文件的 Ruff 格式、Ruff 检查及 `live_poll.py` mypy 通过 |

代码提交 `3afa873`。该修复减少的是 enter 的状态传播收敛等待；它没有消除平台通知、轮询周期或上游首帧本身的延迟，也不能保证每次 enter 都能成功。

### ADR-122 发布核对

- 发布目录 `data/releases/fastenter122-voYtMB`。以 `tailrecover121-j1koklz4/collector-src` 为基线，只替换 `finintel/collection/live_poll.py`；导入检查及 Compose `config -q` 通过。
- 提交、发布文件与容器内文件 SHA-256 均为 `bad117560228164a8a15c0518e163800276f23d1e1e74784a47589b84ffcb69f`。
- 部署前后只读门禁均为 `protected_nonexempt=0`、`exempt=0`、`total=0`。仅重建 Collector，实例 `dcae93966116` 更新为 `1abee426e8de`，健康且重启次数 0；API、DB、Worker、Scheduler、Web、授权出口实例均未变，七个常驻服务健康，无迁移。
- 发布后监控成功轮询：申明辉抖音游标为 `OFFLINE / OFFLINE`，`last_success_at=2026-12-19 15:50:21.238128+00`，`next_poll_at=15:50:26.238128+00`。监控保持开启，下一次自然开播直接进入新版本。
- 真实直播中 enter 瞬时未命中后同轮成功、实际开播到首份媒体的收益，以及真实平台 429/本人验证暂停仍需后续自然场核对。本项当前为 `mock_only`，不能据离线和临时 PG17 结果宣称真实成功收益已验收。
