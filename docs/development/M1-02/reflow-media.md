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

## 待发布与真实复验

尚未在运行中的 Collector 部署。当前直播正在录制，不能为上线中断剩余内容；待本场自然下播并确认无受保护对象后发布 Collector，下一场自然抖音直播核对首次媒体时间、`web/enter` 是否仍被跳过以及最终归档。
