# 抖音已核验 reflow 媒体优先录制

2026-12-19。决策见 [ADR-113](../../adr/ADR-113.md)，涉及 M1-02、AT-045、FLOW-17、CAP-02。

## 真实事故

- 20:46:09 起抖音场次 `9f12ce47-74aa-4f72-afce-9d29ecbfb96d` 由直连状态确认 LIVE，授权 VALID，监控游标为 LIVE。
- 首次直连 reflow 返回固定 `business`，ADR-112 的两秒重试仍为 `business`，随后官方授权页回退成功并通过主播、当次场次、长期房间和 LIVE 核验。监控已经持有本场可用的官方房间响应。
- 自动录制丢弃上述 reflow 媒体，只等待 `web/enter`。前三轮 enter 分别于 20:46:09、20:46:40、20:47:11 返回房间未开播，均未请求或产生媒体；第四轮 20:47:42 才成功进入录制。
- 这次等待造成约 93 秒开头未采集。参考实现的应用路径在 reflow 房间 `status=2` 时直接取其中的媒体地址，不必等待另一个接口的状态传播一致。

## 修复规则

- 同一采集租约下先取官方 reflow，并对 `status_code`、场次、主播 `sec_uid`、长期 `web_rid`、LIVE、DRM、付费、锁定、加密和公开访问状态逐项校验。
- 将核验后的房间交给既有 `douyin_flvs`，复用 AVC、期限、可信 CDN、跳转、候选轮换和单上游门禁。
- 只有 reflow 明确未开播、缺媒体或无可用 AVC 候选等可回退情况才请求 `web/enter`；目标、身份、绑定、权限或访问限制冲突立即停止。
- 不保存平台 URL、Cookie、签名或正文；只保存固定失败分类。

## 离线验证

- `backend/.venv/bin/pytest -q backend/tests/test_auto_capture.py --tb=short`：96 项通过，覆盖 reflow 身份绑定和未开播拒绝。
- `PYTEST_ADDOPTS="-k 'reflow_ready or reflow_fallback'" bash scripts/test_m1_pipeline.sh`：临时 PG17 2 项通过。reflow 就绪时只创建一条录制运行、enter 调用 0 次并实际取得媒体；reflow 未就绪时回退 enter 成功，未产生伪失败。
- `backend/.venv/bin/pytest -q backend/tests --ignore=backend/tests/integration --tb=short`：756 项通过。变更源文件 mypy、全量 Ruff、格式和差异检查通过。
- 原抖音恢复矩阵共 17 项，14 项通过；`partial_header`、`network`、`not_found` 首次媒体失败后的缺口断言失败。对未修改提交 `11a7e13` 的独立快照复跑 `partial_header` 结果相同，确认不是本修复引入；未把该 3 项记作通过。

## 发布与真实复验

- 提交 `488fc2b` 发布到 `data/releases/reflow113-oz6y98`。首次门禁发现当前场次仍在录制的 `SUSPECT_END` 申请，等待其自然下播并确认没有在录运行和有效租约后才继续，没有截断剩余录像。
- 最终门禁只剩申明辉抖音 `web_rid=15600057606` 的 `SUSPECT_END / OFFLINE` 豁免会话；没有活动录制运行、有效租约或 LIVE/UNKNOWN 监控。
- 只重建 Collector，实例 `3d3d33f29ed4` 更新为 `a7a2954b04ed`，健康检查通过并挂载新快照；其余六个常驻业务实例未变，七个服务健康，`/healthz` 返回 `ok`。无数据库迁移。
- 下一次自然抖音直播需核对：监控确认 LIVE 后首次真实媒体时间、reflow 成功时是否跳过 enter、reflow 明确未就绪时是否回退 enter，以及自然下播后的最终归档。

## 同一事故场次的独立遗留问题

第 4 轮在本次发布前继续录制，于 20:54:24 以 `INTERRUPTED / FAILURE`、`recoverable_failure=SpoolTimelineError` 结束，平台场次在 20:57:05 关闭。系统登记了 6 片、362123 毫秒可信前缀；原始 `video-000006.mkv` 约 22.4 秒、对应 TS 和 CSV 仍保留，但尚未登记为可播放媒体。该失败发生在 ADR-113 部署前，不是 reflow 取流导致，也不能由本次修复自动补回。开头约 93 秒从未产生媒体，无法本地恢复；尾部已落盘但未登记的约 22 秒属于另一项待核验恢复问题，不计入本次专项通过范围。
