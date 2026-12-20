# ADR-130 双平台连续录制故障修复复验

2026-12-20，M1-02。依据 [B 站真实复测](bili-live-20261220-1043.md) 与 [抖音真实失败证据](douyin-live-20261220-1056.md) 修复。用户确认抖音实际下播后才开始修改。

## 验收范围与修复证据

- 抖音已跟踪场次仅数字状态离线、enter 未发出时，用已知房间的官方 reflow 独立复核；无可靠结论仍为 UNKNOWN，明确房间结束且数字离线才继续原下播确认。遇到直接会话租约并行提前刷新，原租约有效期内已签发请求仍可核验，凭证明确信息失效会撤销该凭证所有直连租约。
- 双平台录制中监控失新时仍接受已有已授权流的完整媒体；真实 OFFLINE、目标、权限、手停及容量门禁保留。HLS 断线刷新官方候选，严格匹配清单、序号、封装及初始化片后继续原运行，无法证明连续时独立封存和同场重试。
- WebUI 直播跟随延迟目标 18 秒，跟随时允许追赶，回看保持手动定位。详情结束时间标为确认结束。
- B 站事故记录的 2 毫秒间隔实际包核验，旧 MKV 视频末包 PTS 119959 ms、持续 40 ms，后片首视频包 PTS 120001 ms；音频旧末包 119982 ms 持续 21 ms，后片首包 120003 ms。无整帧缺失的证据，保留原始 2 毫秒 PTS 残差及既有回放衔接。录制保护门禁四项为零后从 Collector 调用 `packet_edges.edges`，退出 0。

## 离线测试

| 命令与范围 | 实际结果 |
| --- | --- |
| `PYTEST_ADDOPTS='-k "hls_network_interruption or stale_monitor_does_not_stop or precheck_retry"' bash scripts/test_m1_pipeline.sh` | 临时 PG17 6 项通过、151 项未选、退出 0。双平台真实 FFmpeg 合成 HLS 中断后同运行刷新，无重复原始分片；监控失新后完整保存流；首次候选快速重试。 |
| `bash scripts/test_m1_pipeline.sh` | 两轮各 157 项全通过，分别 139.91 秒、133.74 秒，退出 0。此前发现抖音预检重试缓存过早失效，已修复。 |
| `cd backend && .venv/bin/pytest -q tests --ignore=tests/integration --deselect=tests/test_bili_trial.py::test_bili_auto_serial_connections --tb=short` | 882 passed，1 deselected，51.31 秒，退出 0。 |
| `cd backend && .venv/bin/pytest -q tests/test_bili_trial.py::test_bili_auto_serial_connections --tb=short` | 单独受控执行本地 Unix 套接字，1 passed，退出 0。 |
| Ruff、格式、六个相关源码文件 mypy | 退出 0。 |
| `cd apps/web && pnpm test --maxWorkers=1` | 20 文件、285 项全通过，退出 0。 |
| `pnpm typecheck`、变更文件 ESLint/Prettier、隔离 `pnpm exec vite build` | 全部退出 0。 |

## 验收边界

抖音此次真实历史漏录不能从未收到的字节恢复。已保存媒体、原始 PTS 与错误关场审计均保留。修复效果须再经真实抖音开播、持续录制与自然下播确认；真实 B 站短延迟、跨平台长场压力及五路 72 小时仍待验证。无数据库迁移。

## 增量发布

- 发布快照 `data/releases/offline130-qyatks7a`，基于 `hls129-hxz5ve6q` 仅替换 API、Collector 的六个变更源码，先解析 Compose 配置并验证只有两个源码挂载发生变化。实际执行之前的只读保护门禁为空，待封存预约亦为空，无保护或豁免对象。
- API 更新为 `38dead5373b1`、Collector 更新为 `ce02047e4151`，重启次数均为 0，两个容器内六个变更文件 SHA-256 与仓库逐一一致。DB、Worker、Scheduler、Web、授权出口五个实例保持原有运行，七服务均健康，无迁移。
- Web 构建静态资源增量复制、原子更换入口前再次执行门禁，全部为空。唯一已存在同名且不同的文件为相同哈希 JS 的调试源码映射，保留既有映射；所有实际 JS/CSS 资源一致。`/live` 入口摘要与隔离构建及发布快照一致。实际浏览器刷新历史抖音详情后显示“确认结束”，历史已录时长依旧 00:01:11、原失败提示保留。
- 发布后只读查询抖音监控开启、OFFLINE、5 秒周期、最近成功观测距查询 5 秒、错误 0。B 站按既有单平台监控选择关闭。活动场次、未结束运行和租约均为 0。
- 回滚在保护门禁通过后恢复上一发布 `hls129-hxz5ve6q` 的两个源码挂载及本发布 `previous-index.html`，只重建 API、Collector，保留新旧资源、已保存的媒体及审计记录。
