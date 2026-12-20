# M1-03 · ASR 识别质量和自动校对

用户要求优化真实识别质量、完成自动校对。继承 [在播一次性受控验收](next-live-deploy-20261220.md)，保持独立 Worker 和录制服务保护，不延伸此前单场 ASR 付费授权。

## 原稿观察与音频候选

2026-12-20 23:51，抖音新房间 `764416793518` 对应场次仍 ACTIVE/RECORDING。只读 SQL 返回 39 个原稿，其中 28 段空正文、11 段非空合计 546 字符。取该场前六个已登记 WAV，内存计算 PCM RMS、峰值及候选增益，未修改任何封存文件，未再次发送供应商。

| 序号 | 原稿字符 | RMS（dBFS） | 峰值（dBFS） | 预处理增益（dB） |
| --- | ---: | ---: | ---: | ---: |
| 0 | 0 | -44.7 | -27.7 | 12.0 |
| 1 | 31 | -34.6 | -6.3 | 5.3 |
| 2 | 123 | -33.9 | -5.7 | 4.7 |
| 3 | 0 | -33.0 | -7.6 | 6.6 |
| 4 | 0 | -31.1 | -4.7 | 3.7 |
| 5 | 0 | -31.6 | -11.4 | 10.4 |

六段候选与输入字节长度、WAV 头部、PCM 样本数一致。音频电平不能证明话音存在，也不能证明增强后的识别质量。实际对照将使用同一原音频的原始 WAV 和增强 WAV，保留各自请求号与独立原稿证据，比较非空覆盖率、独立参考转写的 CER、关键财经术语召回和耗时。未授权重发和未核验增益不得上线启用。

## 代码与保护

- `transcription/quality.py` 与真实 ASR 适配器支持 `gain-v1`，默认保留原始输入。任务签名固定预处理策略，响应保存请求音频摘要及 RMS/峰值/增益，原始媒体不修改。
- 新增 PT-025 提示词和候选 Schema。`transcription/real_correction.py` 在正式成功的 ASR 原稿后按场次分页补投，空正文跳过；冻结严格相邻的原始稿版本、词库快照及种子哈希。确定性 Task ID 去重，并限制本次试用的候选任务数量。
- `transcription/candidates.py` 提供全局/博主词条召回、已登记词对与保护校验。种子 `config/ai/correction-glossary.yaml` 复用 POC-04 基础术语，现阶段无审核通过的全局错词映射。默认仅保留建议，真实自动采纳需审核并显式开启。
- `ai/deepseek_correction.py` 接通 Flash Chat JSON 接口，模型路由仅用于真实校对。单场金额与请求次数预留、费用未知拒绝重送、发布前当前原稿与人工版本防覆盖、现有 SSE 事件和原稿时间锚点。原始 PT-001/002 Fake 路径保留。

## 测试和现状

- 在 backend 目录执行 `.venv/bin/pytest -q tests/test_real_correction.py tests/test_deepseek_asr.py tests/test_config.py tests/test_correction_inputs.py tests/test_transcription.py tests/test_ai_prompts.py tests/test_ai_strict_validation.py tests/test_live_maintenance.py --tb=short`，67 项通过，退出 0。验证增强 WAV 的原件保护、实际候选 prompt 编译、候选保护、HTTP Mock、费用、配置和已有 ASR 回归。
- `backend/.venv/bin/python scripts/validate_ai_contracts.py` 通过，33 个 Schema、25 个模板、14 个工具；Ruff、mypy 对变更范围通过。契约静态检查不等于真实模型质量验证。
- 提交 `a4b8c72` 的精确 Git archive 运行 `validate_final_design.py` 和 `validate_ai_contracts.py` 均通过。锁定 HTTPX wheel 摘要核验通过，以 `docker build --network=none --pull=false -t finintel-asr-worker:a4b8c72 data/releases/m103-quality-20261221/context` 构建成功，镜像摘要 `sha256:775107122b66570a7fd6eb704dec583ce2b1eaf962475fe58074b7b1db8a16e0`，构建内 Worker 导入及 FFmpeg/FFprobe 检查通过。构建后只读核对在运七个服务均健康，容器 ID 及启动时间与上一轮部署记录一致，门禁依旧阻止发布。
- 已增加 `tests/integration/test_real_correction_pipeline.py`，覆盖同场真实路由 HTTP Mock、临时 PG17 原稿自动补投、并发去重、费用拒绝及实际原稿/校对稿读取。本轮多次正式录制门禁均发现申明辉当前新抖音房间 ACTIVE、LIVE 游标、在录 run、有效 lease，均不满足唯一豁免；本轮没有启动共享 Docker 临时 PG17 联调，也没有部署 Worker。未使用豁免，未停止录制或重启现有服务。
- 新的真实付费验收预算与自动采纳策略已向用户询问，尚待明确批准，故本轮新增真实 API 请求为零。保留原有一次性 ASR Worker 和既有费用授权。

当前代码离线通过；真实 Flash、原始/增强音频同样本识别效果、正式在播校对发布与质量门槛为待验收。无数据库迁移或公开 API 变更。下一步在录制门禁自然通过后完成临时 PG17 联调，并在新付费授权范围内运行 A/B 验收，质量通过后仅独立发布 Worker。

## 2026-12-21 用户批准及源场次结束后验收

- 用户批准本轮新增 ASR 与 Flash 合计最多 20 次、累计费用不超过 2 元，自动采纳仅限明确词库依据的词对。用户明确 FinIntel 不使用 Whisper，本轮未执行或接入 Whisper。新增的种子词对为保守的明确错字规则，词对仍必须通过模型不确定性、唯一定位、数字及语义保护。相关单测新增完整名称同音错字与涨跌、数字及单位保护。
- 北京时间 00:28，本场录制为 `STOPPED`、场次为 `INTERRUPTED`，原账户已经归档，平台下播状态 UNKNOWN。100 个 ASR Task 全部成功，既有试用刊例价累计计算 0.65563343 元。录制门禁结果为空，未使用豁免。至 00:28:37，正式库登记全部 100 个音频与 50 个视频媒体已删除，非空原稿 51 个。样本冻结前发现原件缺失，未尝试恢复。当前场次不具备真实 ASR 增益 A/B 条件，且 51 个非空文本未命中基本财经词表。已请用户确认是否使用此前批准的 B 站封存样本替代；本场永久文本独立可校对。
- 历史场次授权回归覆盖已解绑场次只允许校对、不恢复 ASR。首次临时 PG17 联调 3 项成功、1 项失败（测试夹具的价格 Decimal 序列化与已有登记 `0.50` 字符串不一致）。统一夹具后运行 `PYTEST_ADDOPTS="-k 'test_real_correction_pipeline or test_closed_archived_pilot_can_correct_but_cannot_resume_asr or test_next_asr_pipeline or test_real_asr_pipeline'" bash scripts/test_m1_pipeline.sh`，4 项通过、185 未选择，退出 0；验证真实 HTTP Mock 校对补投、并发去重、正式原稿与校对版本读取、金额上限、历史授权隔离及已有 ASR 兼容。无正式库迁移。

### 真实 B 站同样本增益 A/B

用户另行确认使用此前已授权并保留的 B 站封存音频副本（房间 `8877477`，场次 `2915675e-0eb7-4ecb-b44c-efd7f03445a4`）。逐一核验五段 WAV 与前次验收的封存摘要、样本数和原稿关联，两个预处理版本分别真实调用一次，十次调用均成功，刊例价计算 0.06673334 元，五个原始版本的文字与前次结果逐字一致。增强后五段中两段完全一致、三段文本不同，出现专名与口语变化；两组均为 5/5 非空。没有独立真值证明增强组识别更优，没有引入其他 ASR 模型。因此本次 Worker 维持 `pcm16-v1` 默认。可选增强保留为后续评价候选。

### 首次真实 Flash 与结果协议修正

北京时间 00:37:10，从提交 `e3a8af6` 构建的 Worker 镜像独立部署成功，场次限定为上面已结束的抖音录制，Flash 试用最多八次、累计 0.4 元、自动采纳仅限已登记的明确词对。录制门禁为空，未使用豁免，Collector 等其他六个服务实例保持不变；原 ASR 归档绑定保护未放宽。

八笔 Flash 请求的账本全部结算，刊例高峰价格计算 0.02416200 元，两个校对任务成功发布原稿版本及事件、六个未通过校对验证。八笔均报告 `finish_reason=stop`，失败记录缺少完整模型决策格式诊断，故不能断言具体失败原因。PT-025 v1.0.1 统一完整 JSON 决策示例，实际单片使用宿主短引用 `s01`，对符合候选 Schema 的裸 JSON 对象允许原值无损封装；最终仍严格引用与语义验证，不修改原稿。实际响应形态和摘要记入费用证据，失败原因按安全类别记录。已结算的失败任务不自动重发。修正后的定向单测 45 项通过，临时 PG17 复测两项通过、187 未选择。

本轮已执行十八次真实请求，累计刊例价计算 0.09089534 元。余下两次预算用于修正后新分片验证，不再重发已结算的失败任务。后续任何新的付费试验需要新授权。
