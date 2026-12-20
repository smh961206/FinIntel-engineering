# M1-02 · 录制质量与快速恢复离线验证

2026-12-20，关联 [ADR-143](../../adr/ADR-143.md)、AT-001、AT-003。范围为双平台现有录制路径。未运行真实平台或部署，未改变 POC 和正式验收状态。

## 变更与证据

| 工作项 | 涉及文件 | 离线结果 |
|---|---|---|
| FLV 首连与 DNS 分类 | `backend/src/finintel/auth/bili_media.py`、`backend/tests/test_flv_egress_recovery.py` | 两平台 EAI_AGAIN 后成功仅建立一次媒体连接。持续临时错误最多两次解析，余量不足、域名不存在、系统错误和空结果不快重试。重试解析返回私网地址仍拒绝。 |
| HLS 清单与 FLV 交接 | `backend/src/finintel/recording/hls_input.py`、`bili_trial.py`、`backend/tests/test_hls_input.py` | 虚拟时钟下目标 5 秒、稳定每 4 秒到片且备用可用时，重复清单在 10 秒触发交接，未就绪时为 12.5 秒。目标 2 秒时为 8 秒。覆盖阻塞清单、长片、抖动、批量交付和慢片下载。 |
| 质量统计与详情 | `openapi.yaml`、`backend/src/finintel/live_read.py`、`recording/quality.py`、`backend/tests/test_recording_read.py`、`backend/tests/integration/test_live_pipeline.py`、`apps/web/src/api/schema.ts`、`pages/live/SessionInfo.tsx` 和 `RecordingNotice.test.tsx` | 合成样本分别显示 14.164 秒接收间隔、1.642 秒恢复耗时。重叠 PTS 区间合并，未核验部分保留未知。PG17 验证详情投影和 800 毫秒双轨缺口。列表不查询历史质量。 |

## 复现

以下最终检查退出码均为 0。首次回归的详情查询顺序和前端测试上下文问题已修正，详情使用相同查询快照，列表测试挂载查询客户端。

- backend 运行 `.venv/bin/python -m pytest -q tests/test_{recording_read,hls_input,flv_egress_recovery,auto_capture,openapi_contract,route_feedback,reconnect_evidence,media_discontinuity,flv_continuity,flv_timeline,recording_candidates,recording_preflight}.py --tb=short`，345 通过。Starlette TestClient 存在弃用警告。
- 根目录运行 `PYTEST_ADDOPTS="-k 'retrying_hls or hls_stall or hls_network_interruption or active_flv_can_switch'" bash scripts/test_m1_pipeline.sh`，隔离 PG17.12 及本地合成媒体 8 通过，169 未选。脚本只对临时内存库运行迁移。事前只读检查在部署实例的两平台会话、监控、未结束运行和有效租约，返回 0 行，无豁免。未更新服务。
- backend 运行 `.venv/bin/ruff check`、`.venv/bin/ruff format --check`（本轮 Python 文件），`.venv/bin/mypy src`（212 个源文件）及改动的三个单元测试文件类型检查。
- apps/web 运行 `node scripts/generate-api.mjs --check`、`node_modules/.bin/tsc --noEmit`、对改动的两个 TSX 运行 ESLint 和 Prettier 检查，`node_modules/.bin/vitest run src/pages/live --maxWorkers=2`，4 个文件 150 通过。模拟 DOM 对媒体播放方法有未实现提示，未验证浏览器解码播放。

设计检查 `backend/.venv/bin/python scripts/validate_final_design.py` 首次因 ADR-142 的状态行格式退出 1。按索引规范统一 ADR-142 和 ADR-143 的状态行，审批状态不变。工作区再次检查因本地存在受保护的 secrets 目录退出 1。随后按 git ls-files 的已跟踪及未忽略新增文件制作无 secrets、.env 和 data 的临时副本，未修改校验器。副本内检查退出 0，56 个任务无环、143 份 ADR 登记一致。`git diff --check` 退出 0。

## 后续

下一项为 M1-02 获得真实测试授权后验证首连、正常迟发清单误判、备用失效及切回 FLV 的接收间隔。旧日志无法证明原故障属于 EAI_AGAIN。多运行跨协议缺口仍需独立媒体依据，已有的片界播放问题不在本次范围。禁止把上述合成时延作为实播提速结论。无新增迁移，回滚见 ADR-143。
