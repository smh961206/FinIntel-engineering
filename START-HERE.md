# FinIntel 工程入口

已有仓库从 `AGENTS.md`、`docs/architecture/decisions.md`、`docs/development/backlog.yaml` 和
`docs/development/progress.yaml` 接续。当前按 ADR-168 推进 M1 直播闭环；历史首次建仓步骤只供复现。

核对当前功能时先看[由代码生成的 Web 清单](docs/design/web-current.md)，再查对应实现和回归测试。规划目标、过去的验收结果与当前实现分别记录。修改共性行为时执行[一致性检查](docs/development/testing.md#代码与现行文档一致性)。

## 历史首次建仓步骤

1. 将 ZIP 解压到独立 Git 仓库，提交**仅文档基线**；先审阅已批准的 ARCH-01～84 与 `docs/development/roadmap.md`。
2. 安装离线检查依赖并运行 README 三个脚本；不启动真实服务。
3. 首个任务 **POC-00**：记录宿主机架构、Docker/Compose、CPU/RAM/磁盘、网络和允许的测试范围；建立 POC 日志、fixture 和可复现命令，确认三方仓库 commit/许可。若不具备 Docker 则明确阻塞，不造结果。
4. 下一任务 POC-01（本地合成流 FFmpeg）与 POC-02（PG17 + 队列）可并行；真实平台授权、DeepSeek 等必须另行明确授权和费用上限。

## 直播开发

实施 M1-01/M1-02 时，先读 docs/adr/ 下的 ADR-016、ADR-025、ADR-026、ADR-027、
ADR-029、ADR-030 和 `docs/architecture/live-room-binding-v2.md`。直播间优先自动绑定。自动解析未命中时按 ADR-058 允许手填，核验成功后锁定。
抖音先保存 `sec_uid` 和数字 UID，按数字 UID 查询开播状态，未开播允许 `web_rid` 为空。
开播后用当次 `provider_room_id` 经 reflow 核验身份并解析长期 `web_rid`。
仅符合 ADR-030 的完整成功响应缺少目标时判为 OFFLINE，异常保持 UNKNOWN，不清空已有绑定。
按 ADR-168 优先 M1-02 → M1-03 → M1-04 → M1-07，M1-06 同步保障服务准入与费用。M1-05 在 M1-02 通过后安排，M2-04 复用其清理能力。
文档状态不代表代码已经实现。

## 历史 POC-00 指令（仅首次建仓）
> 阅读 AGENTS.md、README.md、START-HERE.md 及 backlog.yaml。只执行 POC-00，先运行现有离线契约检查，建立开发环境和风险报告。不要调用真实平台或付费 API，不要实施完整产品；记录实际命令、退出码、阻塞和下一任务。遵循已批准 ARCH-01～84，保留全部 POC 验证要求。完成后更新 progress.yaml。

部署模板有意引用未来入口、lockfile 和构建目录。不得为使 Compose 通过而创建永远返回成功的健康接口或假冒业务实现。
