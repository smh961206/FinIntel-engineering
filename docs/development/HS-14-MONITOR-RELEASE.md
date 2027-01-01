# HS-14-MONITOR-RELEASE · 两个监控目标分窗交付

沿用 [HS-09 接入与回退](HS-09-PROD.md)、[P2](coord-p2.md) 和 [CI3](HS-07-08-CI3.md)。同一合入版本先核 Beszel，再核 Dozzle。两个目标的实际材料、基线、受理窗口、试次和验收独立。原有接收器、监控和业务均保留。应用侧只协调并核验窗口，Windows 原负责人在独立锁内执行已批准的具体动作。

## 核对依据

2027-01-02 在 GitHub 检索 `filelock in:name org:tox-dev archived:false`、`portalocker in:name org:wolph archived:false` 及 flock 相关测试。两库均未归档，近期提交分别含 [4.7.0 发行](https://github.com/tox-dev/filelock/commits/0abb92cf9e7529e9fce6d876fbe94ee08f680cac) 和 [4.5.0 准备及锁清理测试](https://github.com/wolph/portalocker/commits/463a02b85472bc20985ebab69b8b4592d44c6f11)。未在本项目安装或执行二者。

| 方案 | 遇到其他持有者及路径替换时的行为 | 本次取舍 |
|---|---|---|
| filelock [Unix 实现](https://github.com/tox-dev/filelock/blob/0abb92cf9e7529e9fce6d876fbe94ee08f680cac/src/filelock/_native/_unix.py) 和 [文件身份测试](https://github.com/tox-dev/filelock/blob/0abb92cf9e7529e9fce6d876fbe94ee08f680cac/tests/native/test_file_identity.py) | 非阻塞独占，测试等待者打开旧描述符后的互斥 | 保留原锁文件及 inode，冲突让行，不降级到软锁 |
| portalocker [实现](https://github.com/wolph/portalocker/blob/463a02b85472bc20985ebab69b8b4592d44c6f11/portalocker/utils.py) 和 [路径测试](https://github.com/wolph/portalocker/blob/463a02b85472bc20985ebab69b8b4592d44c6f11/portalocker_tests/test_lock_path_hardening.py) | 验证已打开句柄与当前路径的一致性，通用模式允许部分链接 | 取锁后复查身份，沿用 CI 的私有单链接要求 |
| 本工程 | P2 持有作业描述符并在调用前登记 pending，CI 和监控有各自专锁 | 复用现有入口、锁和标准库，补同版分目标验收。无新服务、外部依赖或第三方源码 |

## 交付与窗口

仅本批负责人从原登记树核对 P3 接单、P2 候选和同版主线。保留登记与任务树直到两个窗口核清。主线完整 CI 通过后，先检查实际目标、程序及材料、审批、资源、影响和独立恢复点。只有当次总工程师放行后才可在原交互前台发起相应窗口。GitHub、业务发布和监控操作分别授权。不得把通知、报告、离线测试或窗口状态记作上线。

1. 每个目标由总工程师独立确认仅含摘要的 UTF-8 JSON 清单，文件不超过 4096 字节，单链接 0600，所在私有目录 0700。清单的完整文件 SHA256 从核准来源独立取得，不能用准备执行时临时计算的值代批。清单和目标实值不进仓库。脚本按摘要锁定材料清单，Windows 持锁核实实际原件，双方通过后才允许切换。
2. 清单精确五键。revision 是 P2 合入提交完整 SHA，target 为 `hs-prod/hs09-beszel` 或 `hs-prod/hs09-dozzle`，baseline 是本窗口现场实测标识，materials 是材料代号到完整小写 SHA256 的非空映射，deadline 是已核准截止 UTC 整秒。以短横线分隔的 src、next 摘要前缀必须与同名完整摘要一致。分别绑定应用、转送、列表或接收材料中实际会变更的部分。禁止把脚本、原始配置、地址、身份或日志放入清单。变化后重新审核。
3. 在主工程用 `queue HS-14-MONITOR-RELEASE` 取本分支实际交付号，核对 master、合并树、两个父提交、完整 CI、未释放状态和全库无未核销部署。下列变量 M 为主工程绝对路径，PLAN 为受控清单绝对路径，PIN 为总工核准的清单摘要。DELIVERY 为 P2 交付号，TARGET、BASELINE 逐字匹配该清单。工作目录为本单原树。后一个命令仅在首个命令成功且到达经批准的独立窗口后执行。

```sh
"$M/backend/.venv/bin/python" -I -B "$M/scripts/hs14_monitor_window.py" --check --manifest "$PLAN" --sha256 "$PIN"

"$M/backend/.venv/bin/python" -B "$M/scripts/coord.py" run --resource deploy \
  --delivery "$DELIVERY" --target "$TARGET" --baseline "$BASELINE" -- \
  "$M/backend/.venv/bin/python" -I -B "$M/scripts/hs14_monitor_window.py" --hold --manifest "$PLAN" --sha256 "$PIN"
```

4. [协调入口](../../scripts/hs14_monitor_window.py) 校验 P2 注入的版本、目标、基线、唯一 pending 及继承的作业锁。沿用 guard、worker.lock 和对应服务 deploy.lock，检查 HS-13，冲突或不明即让行。入口没有远程命令和部署记账能力。Windows 再独占原宿主和来宾锁，复查基线、材料、实例、挂载、录制保护、在途费用及实际资源。没有当前批准、所有锁、目标与版本的一致证据时保留现场。
5. 在私有 hs-ci 目录按目标区分 beszel14 和 dozzle14。由 pid 核对进程的 fd9、fd8、fd7 与窗口 guard、CI worker.lock、对应 hs-beszel 或 hs-dozzle 的 deploy.lock 分别同 inode 且持有排他锁。held 精确单行合入 SHA、目标、基线，空格分隔。until 为 UTC 秒。窗口 30 分钟，末 10 分钟仅用于回退，不足完整时间不启动。任何锁、标记、版本、授权或时间失效即停止新增动作。原负责人在执行端已交还窗口后按实际尝试号输入 `close 尝试号`，不得以延长、重建或移除旧标记解阻。
6. 结束后在主工程由原负责人按 [P2 核销](coord-p2.md#集成与发布) 记录该次实际结果。入口失败也可能留下 pending。完全未生效经核实才能记 aborted，结果未知、部分生效或回退未明时保留 pending。已经部署的同一交付同一目标不可重发。两目标不得并发。前一项撤回或现场有变化时须复核后一项依赖。后一个窗口仍用本次交付的同一合入版本与另一个目标的实测基线。最后按实际授权收尾，未公开保持待推，后项合入仍受 CI3 约束。

## 验收与撤回

| 目标 | 独立核验 | 停止与恢复 |
|---|---|---|
| Beszel | 核 Windows 已审 Hub、代理、转送和列表代号与详情归属，逐服务对照开发、TEST 及生产的实际范围。核两轮不同时间的十服务指标、计数变化、卷和网络。容器、包视图及本人 UI 效果分开记录 | 缺项、错配或更新停滞即暂停，Windows 原负责人只恢复本轮增量与原转送，复查原主机指标。不得扩大 Docker 权限或重启业务 |
| Dozzle | 同版接收、转送和客户端联测通过后另开窗口。原三字段事件仍须满足十服务、六状态及精确筛选。增量日志仅限本轮另审白名单，核来源、边界、拒绝样例、跨服务隔离、聚合与独立视图。无事件不能推断在线 | 任一越界、串流或来源不明即停止新增链路，恢复原接收、转送与 UI 入口。保留原事件路径与会话，不得输出真实正文、复制凭据或开启控制功能 |

两端按实际服务基线复核原实例、启动时间、重启计数、挂载、租约与录制连续性。失败时按已审预案恢复并核对，不动其他服务。无自然样本、登录后视图或在途业务证据时单列待验。

## 隔离验证

2027-01-02 在原 unit 队列执行 `python -B -m pytest -q -p no:cacheprovider --tb=short scripts/test_hs14_monitor_release.py`，14 项通过。使用临时 Git、独立 HOME、合成材料及真实本机文件锁。覆盖同版两个目标、错误 CI 与材料、目标串用、前项未核销、重复发布、保护中与锁冲突、截止与回退窗口。validate、regress 和后续 CI 以各自版本和证据编号为准。本记录未验证生产状态。
