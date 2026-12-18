# 移动端与共享媒体交付计划 V1

依据[产品需求](../product/mobile.md)和 [ADR-055](../adr/ADR-055.md)。任务依赖以 [backlog](backlog.yaml) 为准。下表为新增验收标准，全部未运行。任务编号用于交付阶段，早期讨论中的同名需求序号不作为任务 ID。

| 任务 | 验收 ID | 必须提供的证据 |
|---|---|---|
| MOB-P0 | MOBAT-00 | 两台真机分别记录安装与重启、撤销后拒绝旧请求、后台恢复、网络切换及 HLS 子请求结果，合成源与上游延迟分开报告 |
| MOB-M1 | MOBAT-01 | 拒绝生物识别后可走认证恢复，锁定不泄露缓存内容，错误服务器不可登录，窄屏大字和读屏可操作 |
| MOB-M2 | MOBAT-02 | 同作品多来源可展开，断网重启可读最近内容和收藏，未缓存明确提示，重连不重复写入 |
| MOB-M3 | MOBAT-03 | 整场时移跨越热缓存与断流，三端定位同一证据，锁屏、画中画、倍速和断点下载实测，普通到期与显式长期保留隔离 |
| MOB-M4 | MOBAT-04 | 分别验证禁用、免打扰、重复投递、真机锁屏显示与离线点击回连，载荷无观点或标的，服务接受与实际显示分开取证 |
| MOB-M5 | MOBAT-05 | 跨博主回答可查原文版本，未分析部分有提示，过期媒体可读不可播，预算等待不重复收费 |
| MOB-M6 | MOBAT-06 | 三种片段入口保留来源，截取失败保留原引用，源过期后长期片段可播，离线读报告并编辑，冲突不覆盖人工修改 |
| MOB-M7 | MOBAT-07 | 双端分享多图保序，重试无重复分析，短链零网络，未授权链接拒绝采集，未知费用先对账 |
| MOB-M8 | MOBAT-08 | 分别验证推荐回退、报告修订、播报引用、锁屏播放、超预算与供应商失败，保留原报告 |
| MOB-M9 | MOBAT-09 | 汇总前九项及原发布门槛，核对真机版本和授权记录，执行撤销、缓存恢复、清理保护及回退演练，未验证能力不得放行 |

## 契约评审清单

复用 [OpenAPI](../../openapi.yaml)，本次没有新增可调用端点。后续先评审 OpenAPI、DTO、正反例及兼容策略，再生成 TS 客户端类型。以下字段语义为设计输入。

| 边界 | 契约与失败样本 |
|---|---|
| readMedia | 测试完整 200、单区间 206、越界 416、过期 410。校验 Content-Range、长度、媒体类型、版本变化及下载续传。拒绝路径逃逸、符号链接与未授权访问 |
| getPlaylist / readHlsSegment | 清单仅含同一媒体下的受控资源。验证跨媒体替换、过期会话、并发清理及录制重启。评审显式 HLS 内容类型与原生客户端子请求认证 |
| 播放与同步 | 需补充媒体版本、录制代次、时间基、有效区间、缺口、播放模式、设备及操作标识、基础修订号与增量游标。主动回看允许进度倒退，过期写入不得覆盖较新修改 |
| 片段及保护 | 区分整场锁定、独立片段和设备保留。携带证据版本、起止锚点、任务状态及实际可播区间。演练并发截取与清理、半成品恢复、取消保护及共享引用 |
| 通知、分享及播报 | 评审设备注册和撤销、通知去重及补读、分享附件限额与幂等键、报告版本及费用任务引用。设备令牌不进日志，分享图片须校验真实格式 |

## POC 顺序与判定

1. MOB-P0 先用本地合成源和隔离存储，在画面嵌入源时钟。记录首帧、稳定阶段和重连后的端到端延迟分布、卡顿、关键帧及缓冲。目标 30 秒以内，记录超标样本。同步 Web 和双端观看，核对单上游、播放器退出不影响录制。无真实平台授权时保留上游待测。
2. MOB-M3 验证一个及五个录制通道、慢读、断网、旧分片淘汰和磁盘压力。记录 CPU、内存、带宽、积压及录像缺口。播放负载不能阻塞录制。对照原始 PTS 验证从头、跳转、断流、追赶和收播续看，检查纯音频请求无视频数据。
3. MOB-M4 先做离线载荷及去重测试，再验证推送通道。MOB-M8 先以固定报告和合成音频验证引用与费用流程，再评审语音服务。两项各自通过对应 POC 才可正式启用。
4. 新任务的 offline 仅允许离线准备。个人设备安装、签名、真实账号、平台、推送及付费服务分别核实授权范围和费用，缺少条件标记阻塞。每项记录构建版本、设备系统、网络条件、命令、退出码、脱敏证据与未测范围。模拟通过不能替代真机验收。

## 本轮文档自检

2026-12-18，以下命令从仓库根目录运行，仅验证规划一致性。全仓命令 `backend/.venv/bin/python scripts/validate_final_design.py` 在改动前后均因旧 ADR-051～053 索引格式退出 1，任务依赖与进度检查通过。未运行应用、设备、媒体或外部服务。下一项 MOB-P0 离线准备。

```sh
backend/.venv/bin/python - <<'PY'
from pathlib import Path
import re, yaml
def read(file):
    return yaml.safe_load(Path(file).read_text())
tasks = {t['id']: t for t in read('docs/development/backlog.yaml')['tasks']}
progress = read('docs/development/progress.yaml')['tasks']
plan = Path('docs/development/mobile-media.md').read_text()
rows = re.findall(r'^\| (MOB-\w+) \| (MOBAT-\d+) \|', plan, re.M)
assert len(rows) == len(set(a for _, a in rows)) == 10
assert {i for i, _ in rows} == {i for i in tasks if i.startswith('MOB-')}
for i, a in rows:
    assert tasks[i]['acceptance'] == [a] and i in progress
assert all(progress[i]['status'] == 'passed' for i in tasks['MOB-P0']['depends_on'])
paths = read('openapi.yaml')['paths']
for url, op in [('file','readMedia'),('playlist','getPlaylist'),('segments/{segment_id}','readHlsSegment')]:
    assert paths['/media/{media_id}/'+url]['get']['operationId'] == op
for name in ['adr/ADR-055.md','product/mobile.md','development/mobile-media.md']:
    path = Path('docs') / name
    for ref in re.findall(r'\]\(([^)]+)\)', path.read_text()):
        assert (path.parent / ref).is_file(), ref
print('10 项任务、接口引用与链接检查通过')
PY
```

本轮专项自检退出 0，10 项任务、接口引用与链接通过。已修改的跟踪文档执行 `git diff --check` 退出 0。
