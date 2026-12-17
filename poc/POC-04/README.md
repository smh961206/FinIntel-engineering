# POC-04 DeepSeek ASR、Provider 能力与实时隔离

本目录实现 POC-04 的阶段 A：不调用真实 DeepSeek、不使用真实账号密钥、不宣称
ASR/OCR/Vision 质量通过。真实供应商探测必须取得单独的费用预算授权。

## 当前范围

- 官方文档快照：ASR、OCR、Vision、JSON Output、价格和并发限制版本化记录在
  `fixtures/provider-contracts.json`。
- Provider-neutral DTO 与 `DeepSeekClient`：ASR/OCR multipart、Vision 图像内容块、
  JSON mode、严格响应解析、HTTP 错误分类和 Retry-After。
- 预算保护：调用前按最坏可计费量预留，成功后按已确认用量估算结算；请求可能已发出但
  响应未知时标记 unknown，禁止自动再次付费，等待对账。
- FLOW-04 模拟：5 场、每场 30 秒分片和尾片，全局 8/单场 2 的 ASR 并发窗口；覆盖
  超时、乱序、迟到、预算等待和显式缺失，不静默丢稿。
- CAP-05 音频契约：16 位 PCM WAV、8/16/22.05/24/32/44.1/48 kHz、单/双声道、
  120 秒和 8 MiB 上限。

阶段 A 的 `PASS` 只表示本地 HTTP/Fake 契约和状态语义通过，不代表真实 API 可用、
供应商账单一致、ASR CER、OCR 正确率或图表 Vision 质量通过。

## 离线执行

```bash
./scripts/poc04_code_checks.sh
./scripts/poc04_offline_gate.sh /tmp/finintel-poc04-stage-a
```

离线门禁会生成：

- `summary.json`：总体 `MOCK_ONLY` 状态和下一道真实授权门槛。
- `provider-capabilities.json`：文档、Mock 契约、真实探测、真实质量四列分离。
- `contract-probe.json`：ASR/OCR/Vision/JSON mode 的脱敏请求形状。
- `audio-contract.json`：合成音频的格式、时长、大小和 SHA-256。
- `flow04-isolation.json`：并发、P50/P95、乱序、迟到、预算等待和缺失明细。
- `pricing-snapshot.json`：带来源和日期的 Decimal 价格快照。

测试命令不启动产品服务，不访问真实平台或供应商网络。

## 真实付费门槛

真实探测入口为 `python -m finintel_poc04.live_probe`，必须同时提供：

1. 用户批准的授权引用；
2. 单次运行、日、月 CNY 上限和请求次数上限；
3. 权限为 `0600` 的 DeepSeek Key 文件；
4. 已获准发送的 30 秒 PCM WAV 和财经图片；
5. 显式环境变量 `POC04_ENABLE_PAID_CALLS=1`。

入口只做四次 smoke 探测。AI-01 的价格和用量另用账单核对。按 [ADR-045](../../docs/adr/ADR-045.md)，保留模拟 429 测试，真实限流转为正常运行观察，不阻塞 POC-04。
AI-02 需要 60 段真实 30 秒音频与人工真值；AI-03 需要授权的财经图表/公告样本和人工复核。
一次 smoke 不能把 `real_quality` 从 `NOT_RUN` 改为通过。

不要在命令行、日志或证据中写入 API Key、Cookie、签名 URL 或完整敏感响应。

## 60 段 ASR 双轮盲听（本机离线）

在本目录用锁定环境运行。入口只读取本次三批固定格式的本地清单、音频与回执，不访问供应商。
首次准备使用 `.venv/bin/python -m finintel_poc04.listening init`。本机已初始化，重复运行拒绝覆盖。
表格在仓库根目录的 `data/poc04/blind-v1/`，请在本机保留，不提交真实稿件。

1. 在第一轮.md 点击片段链接播放，在 Markdown 源码中只填最后两格。保留重复、口误和原意。
   例如听写填“银行买入沪深300”，实体填“银行、沪深300”。没有金融实体时填“无”。不确定先留空。
   中文数词按听到的字词写，若采用阿拉伯数字需全程使用一致口径。不要使用平台字幕或原始识别稿。
2. 由第二人或本人另一次独立填写第二轮.md。不要复制第一轮。两轮实体集合或听写原文不同均需仲裁。
3. 运行 `.venv/bin/python -m finintel_poc04.listening score` 查看缺项 missing 和冲突 conflicts。
   重新听取争议片段，在仲裁.md 按编号填写最终稿及实体。保留两轮原记录。再运行 score。
   工具只能检查填表状态，不能代替人工确认两轮独立性。修改任一轮后应重新核对已填的仲裁项。

本地试算口径 asr-blind-v1：统一全半角、大小写及负号，去空格和常用标点，保留小数点、正负号、
百分号和代码前导零，不转换汉字数词。逐片计算字符编辑距离，合计除以参考总字符数。
金融实体按每片去重，按规范化字符串在同一片中匹配，拉丁字母及数字边缘防止代码子串误命中；
不合并别名，不做语义消歧。实体总数为零时召回为空。未完成全量复核时不公布部分质量分。
该结果仅用于三批样本基线，未验证噪声与口音覆盖、开发集与留出集分组或校对效果。

## 财经校对候选 v2 离线试验

仅 POC-04 使用 `fixtures/correction-v2/manifest.json`。保留仓库正式 PT-002 v1 和 transcript-correction v1。
在本目录执行 `.venv/bin/python -m pytest -q tests/test_correction.py` 验证合成用例。
本机另可执行 `.venv/bin/python -m finintel_poc04.replay_correction`，依赖原始本地 config.json 和 log.jsonl，
文件缺失或证据不匹配时停止。该命令只输出脱敏诊断，不请求网络或写入校对稿。

调用 preview 时，由宿主提供片段引用、当前原文、冻结的原文 SHA-256、模型候选对象和本片段允许词对。
原词唯一、未与其他建议重叠、词对已获允许且未触发保护时，Python 才构造编辑。模型不得提供信任集合。
默认不允许任何词对。返回 preview 用于送交原有校验器，review 保存未采纳项。禁止将预览直接作为人工真值。

## V3 同样本对照

试验清单见 `fixtures/correction-v3/manifest.json`，沿用 V2 输出契约。按目标正文命中加 3 分、
邻文命中加 1 分，最多取 6 个财经词条。每批对应本次固定的一个素材来源，额外词条最多 4 个。
B3 是上传来源，不能由此认定说话人。相邻片段须同批同视频且采样起点相差 480000，前后各最多 300 字。
未确认的候选仅进入复核。分级区分原文不存在或未变化、保护或冲突、有词条或邻文依据、一般复核。

在本目录运行 `.venv/bin/python -m pytest -q tests/test_context_v3.py` 验证选择和隔离。
本机可用 `.venv/bin/python -m finintel_poc04.compare_correction` 离线核对并输出含私有原文的 Markdown，
保存到 data/poc04/correction-01 下以便播放。依赖该目录的 creator-terms-v3.json、本机三批素材及两版原始日志，
不得提交这些文件。该命令不发起付费请求。输入或输出证据不匹配时拒绝比较。

### 付费探针异常处理（ADR-044）

live_probe 在本仓库 data/poc04/live-ledger 下为每笔请求创建 pending/request.json。即使更换输出目录也会检查同一位置。正常结束后按预留 UUID 归档，settled 金额是预算估算。中断、金额解析失败或结果不明时禁止自动重发。该保护仅覆盖此工作区的 live_probe，独立脚本与其他副本不共享该记录。

停止探针后，核对原始请求、授权、供应商逐笔记录和人民币实扣。只有取得可归属的凭证，才可离线调用 `ProbeJournal(JOURNAL_ROOT).reconcile_pending(reservation_id, request_key, actual_cny)`，参数依次为 request.json 中的 UUID 对象、原请求键和 Decimal 实扣。重复相同回执不重复入账，冲突或文件损坏时保留现场。不能凭日汇总猜测单笔费用、删除 pending 或自动补发。对账不会续用已消耗的授权，下一轮仍需单独批准。

## 方案 C 本地复核台

在本机双击 [启动复核台.command](启动复核台.command)，或在仓库根运行 `./poc/POC-04/启动复核台.command`。使用已有 POC 虚拟环境、apps/web 的 TypeScript 和本地 data/poc04 评测包。无需 API Key。浏览器访问 http://127.0.0.1:18764/ 。仅启动一个实例，终端按 Ctrl+C 停止。缺少真实素材时不会自动下载或填充演示数据。

1. 先在 AI 辅助组播放一段，改正初稿中的人名、公司、数字和否定词。选中文字后点击“添加选中文字”，没有实体可点“无金融实体”。确认并继续，存疑点“稍后复核”。
2. 独立盲听组按原话听写。图表可放大拖动，单位未标填“未标”。两轮之间请间隔一段时间或更换标注者。每轮全部确认后锁定，分歧才进入仲裁。
3. 草稿和已确认记录保存在 Git 忽略的 data/poc04/desk-v1/state.json。离开前确认顶部显示已保存。原始表单与命令行 listening score 不读取这份进度。以网页结果为准，不要同时维护两套答案。
4. 导出 Markdown 只含双轮定稿和仲裁完成的记录。保留本机副本，避免上传含原文的导出文件。图表数字命中不检查列名和单位。60 段盲听指标不会混入 40 段辅助稿。

在本目录运行 `../../apps/web/node_modules/.bin/tsc -p review/tsconfig.json`，再运行 `.venv/bin/python review/browser_check.py` 做临时进度浏览器检查。依赖本机 Chrome、Node 和 Playwright，可用 PLAYWRIGHT_MODULE 指定其 Node 包目录。浏览器测试使用正式素材和单独的临时答案。

## Codex 候选重点抽检

用 Chrome 打开本机 data/poc04/codex-review-v1/重点抽检.html。对照原音、原图和机器候选，正确时点「确认候选」，有误时填写修正后点「已纠正」，无法辨认时写明疑点并点「存疑」。编辑备注会清除该条判定。点击「下一条待检」跳转。进度保存在当前浏览器，建议单标签使用，离开前点击「导出记录」保留 Markdown。文件移动、隐私模式或清理浏览器数据可能导致进度不可见。机器候选和抽检记录均不写入独立评分。

在 poc/POC-04 目录执行以下命令可从已有机器草稿重建页面。缺少私有材料时无法生成。

```sh
../../apps/web/node_modules/.bin/tsc -p review/tsconfig.json
.venv/bin/python -m finintel_poc04.spot
node review/spot_check.cjs
```
