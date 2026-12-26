# M0-07 · 确认范围与追溯验收

2026-12-27。基线 218cd020，范围 UI-039。[讨论索引](../product/confirmed/README.md)按 4、10、12、16、21、17、20、24、24、24、24、24、24、24、24、24、18 逐轮核对。合计 334，按整项划分为 13 已实现、210 需重构、111 未实现。原 61 项业务与移动任务保留，新增 11 项增量。归属覆盖只证明编号及任务映射完整。旧版文件的可见范围见[对照](../product/confirmed/reference.md)。

- `PYTHONPATH=backend/src:scripts backend/.venv/bin/python -m pytest -q scripts/test_task_context.py scripts/test_ui_docs.py scripts/test_adr_relations.py` 退出 0，22 项通过。反例覆盖遗漏、重复、越界及逆序。
- `backend/.venv/bin/python scripts/adr_relations.py --check` 退出 0，311 条决策和 98 对关系。
- `backend/.venv/bin/python scripts/task_context.py --decision D17-02` 退出 0，定位 M1-10 和 UI-041，原任务 M1-08、M1-06，区分离线与正式依赖。
- 仅为文档和计划验收。未授权新的外部调用，未执行平台、付费、真机、真实恢复或业务验收。无运行时和数据库迁移，回退本次文档与检查脚本须一同恢复对应任务和 UI 编号。
- 提交快照中 `backend/.venv/bin/python scripts/validate_final_design.py` 退出 0，72 项任务无环，209 个验收及 POC 编号已映射。首次 `pnpm --dir apps/web docs:check` 发现目标导航误写入现行路由表，已分开记录，复测 5 项通过，退出 0。
