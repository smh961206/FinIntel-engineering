# M1-02 · B 站合成媒体候选核查

2026-12-17。补充 [AT-044](../../product/PRD.md) 离线证据，承接[单次状态观测](bili.md)、[ADR-026](../../adr/ADR-026.md) 与[录制契约](../../architecture/capture-media.md)。协议优先级参考 [POC-03](../../../poc/POC-03/finintel_poc03/stage_b2.py)。

[候选检查器](../../../backend/src/finintel/recording/candidates.py)只检查同一份合成响应。要求 UID 和标准房间号一致、明确直播中、未隐藏、未锁定、未加密。仅保留显式无 DRM 的 AVC 样本，依次优先 FLV、HLS TS、HLS fMP4，重复地址只检查一次。只返回协议、清晰度编号和有效期。完整地址不进入摘要、日志、数据库或队列。

合成样本限定 HTTPS 域名主机与单个十位十进制 expires 参数，按 UTC 秒比较。此字段仅用于测试，真实平台签名及期限语义仍待验证。at_time 复核会剔除到期项，时间回退也不会从已过滤结果复原地址。

| 状态 | 含义 |
| --- | --- |
| READY | 有符合上述条件且尚未到期的候选，不授予取流或开录权限 |
| EXPIRED | 已知期限的候选均到期 |
| EXPIRY_UNKNOWN | 无有效候选，且有期限缺失、冲突或格式不明的条目 |
| UNAVAILABLE | 访问条件不满足或无支持的候选 |

## 验证与回退

backend 目录对 src/finintel/recording/candidates.py 和 tests/test_recording_candidates.py 运行 `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy`，修正测试类型和断言后均退出 0。`.venv/bin/pytest -q tests/test_recording_candidates.py --tb=short` 退出 0，22 项通过。联调见[并行记录](../M1-parallel.md)。

未修改网关、访问平台或下载媒体。无新增迁移，回退时同步撤下候选检查器和关联调用。
