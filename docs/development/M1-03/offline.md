# M1-03 实时转写与校对 · 首轮离线验证

2026-12-17。状态为进行中。覆盖 FR-04、ARCH-21/22、ADR-013 规定的部分领域逻辑。AT-004、DB-05、CAP-05、AI-02、FLOW-04、UI-008 均保留正式验收。

## 输入及输出边界

- [音频校验](../../../backend/src/finintel/transcription/audio.py)只接收录制 Worker 封存的 44 字节规范 WAV 头与 PCM16 单声道 16 kHz 数据。以实际样本数计算时长，毫秒向上取整，尾片不补足 30 秒。按完整 WAV 字节计算 SHA-256。幂等键覆盖 run、序号、字节摘要、预处理版本、供应商与模型配置摘要、重跑代次。调用者负责校验媒体引用与音频内容一致、实际权限及预算。
- [转写投影](../../../backend/src/finintel/transcription/__init__.py)由每场直播的串行发布者维护。封存顺序登记，各 run 序号从 0 开始，同一分片重复登记不重置等待时间，拒绝重叠和输入变化。乱序识别仍按会话偏移展示。空字符串保留为识别结果，未返回为 None。录制断流区间由上游记录，不用文字或无声分片填补。
- 快照提供连续完成数 watermark 与可处理前缀长度 ready_count。登记满 90 秒仍未识别的分片可作为明确缺口 gaps 前进。等待时长可配置。迟到结果进入新快照，保留已交付旧快照。下游仍需持久化修订及触发受影响主题重建。
- history 首项为不可覆盖的原始识别，后续校对保存理由、来源、时间和模型信息。版本不符时拒绝发布，模型不能覆盖人工稿。仅使用 SEGMENT 定位。此内存投影不承担跨进程 CAS、任务权威或审计存储职责。

## 验证及限制

[领域测试](../../../backend/tests/test_transcription.py)与[合成流联调](../../../backend/tests/test_transcription_recording.py)在 backend 下执行。首次 Registry 测试发现既有 FakeProvider 缺少 estimate_asr，未通过运行时协议检查。合成流由本机 FFmpeg 生成短正弦 TS，经 M1-02 解码并核对 M1-03 尾片边界。没有访问平台或付费服务。

尚需接入 Task、预算、Outbox、费用未知对账、原始响应与用量保存、DocumentVersion 事务、迟到结果审计和 PT-001/002 校对。尚未验证重启、模型质量及真实端到端时效。无数据库迁移。回滚时同步撤回上述模块及引用它的测试和调用方。

补齐 FakeProvider 协议后复测，以下命令均退出 0。ASR 响应来自本地 Fake，未验证真实供应商。

| 命令 | 结果 |
| --- | --- |
| `.venv/bin/ruff check src/finintel/transcription tests/test_transcription*.py` | 通过 |
| `.venv/bin/ruff format --check src/finintel/transcription tests/test_transcription*.py` | 4 文件通过 |
| `.venv/bin/mypy src/finintel/transcription tests/test_transcription*.py` | 4 文件通过 |
| `.venv/bin/pytest -q tests/test_transcription*.py tests/test_ai_providers.py` | 34 项通过，含本轮新增 12 项 |
