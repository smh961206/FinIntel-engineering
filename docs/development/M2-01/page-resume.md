# M2-01 增量分页续接与页间让行

2027-01-01，M2-01-RESUME。针对 [FR-02.2、FR-03.1](../../product/PRD.md#fr-031-作品增量轮询与中断恢复m2-01)、[D10-05](../../product/confirmed/content.md)、[ADR-022](../../adr/ADR-022.md)、[ADR-057](../../adr/ADR-057.md) 和 [ADR-059](../../adr/ADR-059.md)。范围为 AT-057、AT-060 的应用层子场景。#54 的合成测试由用例安排首、次页和重试。[PublicationPoll](../../../backend/src/finintel/collection/publication_poll.py) 原先只读单页，保存确认前如何阻止下一页、异常后从何处恢复，需要应用代码承接。

## 定案前调研

本轮在 GitHub 检索 `botocore`（boto）、`client-go`（kubernetes），核对分页源码、测试、发布和维护记录。两库查询时均未归档，所读开发提交与发布版本分开记录。比较同一场景，首批保存后遇第二页异常、重复位置或取消，要求已确认的页保留，后续请求不得绕过调度。

| 候选与证据 | 与本地实现的取舍 |
|---|---|
| boto/botocore，Apache-2.0。[d5523f5a 修正 S3 解析开销](https://github.com/boto/botocore/commit/d5523f5a7dd3c4354bf1a95f19c201ad8a213151)，[1.45.11 变更记录](https://github.com/boto/botocore/blob/d5523f5a7dd3c4354bf1a95f19c201ad8a213151/CHANGELOG.rst#L5)。[分页源码](https://github.com/boto/botocore/blob/d5523f5a7dd3c4354bf1a95f19c201ad8a213151/botocore/paginate.py#L306-L331)、[重复令牌](https://github.com/boto/botocore/blob/d5523f5a7dd3c4354bf1a95f19c201ad8a213151/tests/unit/test_paginate.py#L184-L192)、[中途恢复](https://github.com/boto/botocore/blob/d5523f5a7dd3c4354bf1a95f19c201ad8a213151/tests/unit/test_paginate.py#L1046-L1070) | 同步迭代器用续页令牌恢复，防止连续取得相同令牌。本地按整页确认，先查本批已见位置，避免将重复位置交付保存。异常中不回显令牌。无需引入 SDK 及半页截断协议。 |
| kubernetes/client-go，Apache-2.0。[1bb406b7 维护租约释放上下文](https://github.com/kubernetes/client-go/commit/1bb406b789ffb5f131e72ac1f1678f03f1031f1f)，[v0.34.1 依赖更新](https://github.com/kubernetes/client-go/commit/d033c497ffef47be9b4f81abde5c3d94dd78089a)。[逐块读取](https://github.com/kubernetes/client-go/blob/1bb406b789ffb5f131e72ac1f1678f03f1031f1f/tools/pager/pager.go#L254-L288)、[第二页过期和取消](https://github.com/kubernetes/client-go/blob/1bb406b789ffb5f131e72ac1f1678f03f1031f1f/tools/pager/pager_test.go#L284-L305)、[错误传播](https://github.com/kubernetes/client-go/blob/1bb406b789ffb5f131e72ac1f1678f03f1031f1f/tools/pager/pager_test.go#L341-L362) | 采用每块处理完成后才使用下一位置、调用方取消即退出的顺序。后台缓冲预取会提前占用请求预算，过期后全量重读可能挤占直播，不采用。沿用现有 Python 异步调度，无新服务。 |

只参考设计，独立实现。未引入或复制第三方代码、依赖、配置，NOTICE 和 SBOM 无变化。GitHub 检索还发现 googleapis/python-api-core 已归档，未选用。

## 应用层变更

- `PublicationPoll.scan_incremental` 接收已授权会话、来源、最近确认的位置以及本批页数上限。每页都走原 `read_page`，重新核对账号、会话和冷却状态，复用同一平台的调度器。上页读完即让出请求名额，等待保存时直播能继续。未预取，也不修改调度优先级。
- `PublicationPosition` 将续读位置限定在账号、作者、绑定版本和来源内。抖音作品、B 站视频与图文分开续读。列表位置不代替分 P 的 cid 或作品去重键。拒绝来源错配、本批内重复游标、空白游标、非终止空页和 B 站图文空页。
- 每页处理成功须获得明确的 `True` 回执。达到批次上限返回下一位置，确认终页后返回 `None`。保存未确认、超时或取消时中断，调用者重读最近已提交位置后恢复。保存过程中禁止同一实例重复扫描同一账号同一来源。
- 平台适配器负责核验页面归属和终页信号。保存端仍须在同一事务中校验绑定及预期位置，幂等登记作品和任务并持久化下一位置。实例内互斥不提供跨进程排他，本批去环也不覆盖跨批循环。

## 验证与交接

在原登记树通过 `coord run --resource heavy` 执行断网隔离回归。源文件和测试只读，数据库、网络、业务目录和真实凭据均未接入。下列命令在隔离环境的 backend 根目录执行。

```sh
ruff check --no-cache src/finintel/collection/publication_poll.py tests/test_publication_resume.py
ruff format --no-cache --check src/finintel/collection/publication_poll.py tests/test_publication_resume.py
python -B -m pytest -q -p no:cacheprovider --tb=short tests/test_publication_resume.py tests/test_publication_page_priority.py tests/test_monitor_dispatch.py tests/test_monitor_verification.py
MYPYPATH=tests python -B -m mypy --follow-imports=silent --cache-dir=/tmp/mypy src/finintel/collection/publication_poll.py tests/test_publication_resume.py
```

- 首轮 47 项用例通过。Ruff 指出组合断言 PT018，拆分后复验，静态检查、格式、类型检查均通过，47 项通过。包括 [新增 12 项](../../../backend/tests/test_publication_resume.py)，覆盖跨页中断和恢复、批次上限、保存回执和取消、循环位置、来源隔离、绑定失效、租约失效及直播插队。
- M2-01 仍在进行。无真实样本，平台分页、并发落库、跨进程恢复、正式派发消费与全链路录制影响待验。未打开监听，无数据库迁移、运行配置、调度或录制核心修改。回退本次变更即可恢复原单页接口。
- 下一项可独立验证合成列表页的来源、作者及终页判定。正式启用前还须验证保存事务的提交与重放，并在另行授权后验收真实平台样本。
