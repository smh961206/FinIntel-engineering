# M2-01 · B 站分 P 清单差异离线证据

2026-12-27，基线 `517d6130`，独立分支 `codex/m201-bili-pages-2de7`。实现提交
`34378d18`、`91cc8008`。AT-046、AT-047 仅有领域层证据，产品验收均为 `NOT_RUN`。

## 输入与结果

[领域模块](../../../backend/src/finintel/collection/bili_parts.py)按
[ADR-037](../../adr/ADR-037.md)和[分 P 规格](../../architecture/bilibili-video-parts.md)
实现纯函数 `observe_bili_parts(target, detail, *, previous, observed_at)`。

1. `target` 是预期 BV 和作者 UID。`detail` 是授权适配器归一化后的完整视频清单，
   本轮仅用合成数据。作者 UID 和 cid 使用规范正十进制字符串。适配器必须独立核实
   `complete` 与 `part_count`，不能用已解析条数推断完整性。错误或未授权响应不能转成成功详情。
2. 新发现且已纳入本次处理范围的 BV 传 `previous=None`。已知 BV 即使不在新作列表也可
   单独比较，须传同目标上一份成功的 `BiliPartState`，含历次见过的 cid 及媒体对照。
   仅传最近一次在列的 cid 会丢失已消失的身份，调用层须保留完整历史。
   账号首次启用时建基线和用户选择导入哪些分 P 仍由上游决定。
3. 观测时间要求带时区，内部统一到 UTC。清单哈希排除观测时间。等价观测只刷新成功时间，
   更早的观测、同一时刻互相冲突的清单、目标不符或畸形详情抛出 `ValueError`。
   调用层应保留旧状态并记录失败。时间比较不承担事务并发控制。
4. 输出 `state`、按 cid 记录的 `changes` 和仅在当前 BV 内有效的 `media_candidates`。
   首次可用或两次可比较的完整媒体 SHA-256 不同时列为候选。仅有时长、大小等弱线索变化，
   或重现时缺乏可比指纹，保留原对照并标记 `verification_pending`。首次补得指纹不能
   证明旧媒体已变，之后取得不同的可信指纹才可判断替换。这些字段均不授权下载或付费。

## 无网回归

[专用测试](../../../backend/tests/test_bili_parts.py)对照[验收矩阵](../M2-preimplementation/acceptance-matrix.md)。

| 范围 | 实测结果 |
|---|---|
| AT-046-1～3 | 同一 BV 由 1P 增至 2P、3P，仅新 cid 列为候选。重放相同输入得到相同差异，已采纳后再查无差异。 |
| AT-046-4 部分 | 拒绝空清单、缺失或重复标识、矛盾序号、类型或作者错误、22 P 截到 20 P、过期观测及当前项历史缺失。完整详情恢复后可继续比较。 |
| AT-047-1～4 | 单独改标题、同位置替换、重排、跨多轮消失和恢复，以及状态 JSON 往返均保留原身份。三个 cid 的 15 种非空排列两两比较共 225 组，每组再重放并恢复原清单。 |
| AT-047-5～6 | 区分可信替换、弱线索、首次补得指纹和不可用期间的变化。仅受影响的可用分 P 列为候选。 |

补测复现了首次缺指纹后漏判两次不同指纹，以及历史缺项后把改标题错报为新增。
`91cc8008` 同时保留待核对指纹并校验历史，加入对应回归。

在本工作树根目录使用现成的 Python 3.12.12 环境，已核实模块加载自当前工作树。
以下命令分别退出 0，Ruff 及 mypy 检查两个文件，pytest 为 **44 passed**，无跳过。

```sh
cd backend
export PYTHONPATH=src PYTHONDONTWRITEBYTECODE=1
python_bin=/Users/shenminghui/FinIntel-engineering/backend/.venv/bin/python
"$python_bin" -m ruff check src/finintel/collection/bili_parts.py tests/test_bili_parts.py
"$python_bin" -m ruff format --check src/finintel/collection/bili_parts.py tests/test_bili_parts.py
"$python_bin" -m mypy src/finintel/collection/bili_parts.py tests/test_bili_parts.py
"$python_bin" -m pytest -q tests/test_bili_parts.py
```

## 复用、限制与回退

- 核对 [ADR-022 的候选与来源](../../adr/ADR-022.md)及本仓库
  [POC-03](../../../poc/POC-03/finintel_poc03/stage_b3.py) 的 `_bilibili_video_record`。
  POC 仅输出前 20 项，不能直接作为生产清单。既有外部参考侧重列表分页，维护状态未重新核验。
  本次沿用项目 Pydantic 与 `canonical_sha256`，自行实现差异规则，无上游代码复制或新增依赖。
- 未接平台请求、限流或 401/429 恢复、已知 BV 定时复查、游标、数据库、任务、Outbox、API 或 UI。
  未实测旧引用解析、下载次数或计费。单元 UUID 映射、并发提交与重复任务须在正式集成时核验。
  同一媒体版本再次成为当前版本时仍需按内部单元、输入版本、阶段契约及配置检查任务幂等。
  同属一个 BV 不生成系列关系，AT-048 未执行。
- 无迁移和服务切换，无需部署门禁或运行时回退。可按逆序回退上述两个代码提交。

## 串行集成建议

本分支未写共享文件。合入后由集成人在 `docs/development/progress.yaml` 的
`tasks.M2-01` 合并以下字段，保留原有授权和联合验收记录。

```yaml
status: in_progress
evidence:
  - docs/development/M2-01/bili-parts-offline-20261227.md
remaining: B 站分 P 差异已有离线单测。AT-057～059 已有接入准备和部分冷却证据。正式作品轮询、分页、详情复查、入库、任务、验证恢复、双向联合调度与产品验收待完成。
```

同步 `docs/development/backlog.yaml` 的 M2-01 状态。
`docs/development/traceability.md` 的 AT-046、AT-047 建议保留 `NOT_RUN`，追加
`[分 P 领域层离线证据](M2-01/bili-parts-offline-20261227.md)，正式采集及持久化未验`。
`docs/architecture/bilibili-video-parts.md` 状态建议改为“清单差异已有离线实现，正式采集待接入”。
本轮沿用 ADR-037，无新增架构决定。下一步可评审稳定身份映射与完整清单输入契约，
明确历史缺项处理及短事务内的幂等边界，后续实施另按授权范围安排。
