# M1-02 · FLV 重连收件时钟与封存缺口

2026-12-27，牛马13。基线 `517d6130`，独立分支 `codex/m102-reconnect-febc`。修复 `0f994493`，扩展回归 `f5d03d4d`。AT-003、CAP-04 为离线局部证据，M1-02 仍为 `in_progress`。未合入主线、推送或部署。

## 10:54 李大霄抖音场

本场在首轮内重新打开 FLV，继续收取媒体。交接记录上游连接结束。现有证据不能证明本地导致上游结束，也无法判定本次间隔受下述计时偏差影响多少。保留封存缺口，禁止把重连等待当作可补录的字节。

| 指标 | 数值 | 证据及适用范围 |
|---|---:|---|
| 检测中断至恢复 | 1,506 ms | [12:07 复查](acceptance-20261227.md#1207-复查与-at-003-验收修正)记载首份续录媒体于 11:50:30.595501 到达。此前打开时间为 11:50:30.581610 |
| 前后媒体收件间隔 | 1,507 ms | 旧版在守卫返回后取时，反映本地处理链上的间隔。连接打开时的 `last_stream_gap_ms` 是暂估，首个实际媒体标签交付后更新 |
| 音频分片空档 | 1,719 ms | [序号 594 → 595](acceptance-20261227.md#1054-场自然重连与分片边界)，区间 `[3363598, 3365317)`。单轨分片不足以定位双轨共同缺失 |
| 封存后双轨缺口 | 1,444 ms | 协调方本次交接。基线中的本场记录截至 12:07 仍待封存核验，本专项没有读取真实媒体或复核缺口端点和两侧解码 |

## 可复现的本地问题

[当时挂载记录](acceptance-20261227.md#运行版本的只读样本)指向 `0d3f108d`。该提交与基线的 [bili_trial.py](../../../backend/src/finintel/recording/bili_trial.py) 有版本差异，但两者都在 `flv_tags` 读完标签、等待预取收尾和守卫、交付标签后才给 `FlvContinuity.accept` 取时。给守卫加入 300 ms **合成等待**，其余时刻固定，双平台均复现以下结果。

| 等待发生处 | 合成收件间隔 | 两个旧版本的记录 | 修复后 |
|---|---:|---:|---:|
| 断流前最后一包读完后 | 1,507 ms | 1,207 ms | 1,507 ms |
| 重连首包读完后 | 3,507 ms | 3,807 ms | 3,507 ms |

唯一的实现变更在 `bili_trial.py`。内部 `flv_tags` 新增可选参数 `receipt`，按连接记录完整音视频标签读毕的单调时钟及首包 UTC。脚本、配置、结束标记和半截标签不推进时钟。守卫通过后才交付，断流前的基准仍只取 [FlvContinuity](../../../backend/src/finintel/recording/flv_continuity.py) 已接纳的末包。保留中断检测时刻、同场新观测要求、单上游、原限频与退避。接收时钟仍包含读取之前的排队时间，不能测得平台实际发送时间。

沿用 [ADR-118](../../adr/ADR-118.md)、[ADR-140](../../adr/ADR-140.md)、[ADR-147](../../adr/ADR-147.md) 和 [ADR-217](../../adr/ADR-217.md) 的既有录制与观测逻辑。沿用 [ADR-133](../../adr/ADR-133.md) 与 [ADR-306](../../adr/ADR-306.md) 的双轨判定，无需新增依赖、第三方实现或平台请求。未改变回放、调度、重试授权、共享契约及任何恢复写入逻辑。

## 合成边界

[专属用例](../../../backend/tests/test_flv_reconnect_boundary.py)包含 18 项双平台内存流和 7 项封存回归。检查单连接释放、完整 EOF 后迟到的旧探测、半截标签、手停、无媒体重连、解码配置变化、同轨回退及两轨正文和相对时间。模拟授权、存储、媒体出口和监督器，保留真实的标签读取、同场观测判断与续录逻辑。

封存用例给出一组独立的合成数据。上段末视频 DTS 为 1,000 ms，展示偏移 23 ms，包时长 40 ms，末音频结束于 1,023 ms。接续相隔 1,507 ms，下一音频从 2,507 ms 开始，视频从 2,537 ms 开始。两轨共同未覆盖 `[1063, 2507)`，宽度 1,444 ms。这仅证明两种计量可以同时成立。不能把 63 ms 作为本场归因或固定修正量。

测试仅在临时目录写入合成 CSV 和占位字节，替换包范围读取，走 [派生时间轴](../../../backend/src/finintel/recording/flv_timeline.py)、[封存清单](../../../backend/src/finintel/recording/supervisor.py)及[缺口扫描](../../../backend/src/finintel/recording/media_discontinuity.py)。片内和相接片界仅登记一次 `MEDIA_DISCONTINUITY / PTS`，片间空档只登记外层 `MEDIA_GAP`。单轨空档不报双轨缺口，包证据缺失保留 `PENDING`。双轨交集 249 ms 不登记，250 ms 登记。未改阈值或填充音视频。

## 复现与结果

在仓库根目录指定已安装锁定依赖的虚拟环境。该工作树没有独立虚拟环境，本轮仅借用主仓解释器和 Ruff，以 `-B` 禁止写入字节码，显式从当前工作树或临时导出目录导入源码。下面的三个版本分别串行执行。

```sh
VENV="$HOME/FinIntel-engineering/backend/.venv"
for revision in 0d3f108d 517d6130 f5d03d4d
do
  base=$(mktemp -d /private/tmp/m102-reconnect-febc.XXXXXXXX)
  git archive "$revision" backend/src backend/pyproject.toml backend/tests/test_flv_continuity.py | tar -x -C "$base"
  if test "$revision" = 0d3f108d
  then
    git show f5d03d4d:backend/tests/test_flv_reconnect_boundary.py | sed '/monkeypatch.setattr(trial, "_cooling_down"/d' > "$base/backend/tests/test_flv_reconnect_boundary.py"
  else
    git archive f5d03d4d backend/tests/test_flv_reconnect_boundary.py | tar -x -C "$base"
  fi
  (cd "$base/backend" && PYTHONPATH=src:tests "$VENV/bin/python" -B -m pytest -p no:cacheprovider --tb=short -q tests/test_flv_reconnect_boundary.py)
done
```

两个旧版本均 4 失败、21 通过，退出 1。失败限于两平台的 `slow_tail` 和 `slow_head`。历史提交没有 `_cooling_down`，仅移除对应测试模拟，源码未改。修复版独立导出及当前工作树均 25 通过，退出 0。以下两组定向回归分别 140 通过、3 未选，33 通过、59 未选，均退出 0。25 项专属用例已包含在 140 项内。Ruff 检查、格式、严格 mypy 和差异检查退出 0。

```sh
cd backend
export PYTHONPATH=src:tests
"$VENV/bin/python" -B -m pytest -p no:cacheprovider --tb=short -q \
  tests/test_flv_reconnect_boundary.py tests/test_media_cooldown.py \
  tests/test_flv_continuity.py tests/test_flv_timeline.py tests/test_media_discontinuity.py \
  tests/test_playback_evidence.py tests/test_recording_acceptance.py \
  --deselect=tests/test_flv_continuity.py::test_reconnected_flv_tags_remain_one_decodable_stream \
  --deselect=tests/test_media_discontinuity.py::test_real_mkv_with_internal_packet_timestamp_jump \
  --deselect=tests/test_recording_acceptance.py::test_observe_72_hours_clock
"$VENV/bin/python" -B -m pytest -p no:cacheprovider --tb=short -q tests/test_bili_trial.py -k 'flv or eof or safe_retry or adaptive_media'
"$VENV/bin/ruff" format --check --no-cache src/finintel/recording/bili_trial.py tests/test_flv_reconnect_boundary.py
"$VENV/bin/ruff" check --no-cache src/finintel/recording/bili_trial.py tests/test_flv_reconnect_boundary.py
MYPYPATH=src:tests "$VENV/bin/python" -B -m mypy --strict src/finintel/recording/bili_trial.py tests/test_flv_reconnect_boundary.py
git diff --check 517d6130..HEAD
```

## 串行集成交接

- `docs/development/progress.yaml` 的 `tasks.M1-02.evidence` 建议追加 `docs/development/M1-02/flv-reconnect-clock-20261227.md`。保留原任务状态和其他待验项。
- `docs/development/M1-02/acceptance-20261227.md` 的 AT-003 行建议补充「双平台 FLV 收件计时修复离线回归通过。10:54 场封存双轨缺口 1,444 ms 据交接，未证实守卫等待参与。待关联正式封存证据、缺口两侧解码及修复版自然重连复验。」
- 无数据库迁移、无公开接口变更。回退仅撤销 `0f994493` 中 `bili_trial.py` 的对应改动，保留并行修改和历史证据。正式集成时按新基线复测。任何 Collector 切换或回退须按全平台、全账号保护门禁重新检查。
- 本轮未运行 PG、FFmpeg、FFprobe、浏览器、部署门禁或线上操作，未访问真实媒体、密钥或平台。下一个可独立步骤是协调方串行集成并重跑以上离线用例。重测与真实复验留给获授权的后续阶段。
