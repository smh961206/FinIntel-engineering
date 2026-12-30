# HS-12-PROD · 生产迁移准入

## 2026-12-30 适配前调研

当前采集器只验证了 ARM64。目标为不放宽命名空间、网络和进程权限的 Linux AMD64。GitHub 检索 moby/moby、microsoft/playwright，比较启动、拒绝越权和渲染进程隔离。

- Moby v27.5.1 的 [系统调用表](https://github.com/moby/moby/blob/4c9b3b011ae4c30145a7b344c870bdda01b454e2/profiles/seccomp/default_linux.go#L526) 按架构区分 arch_prctl，[容器拒绝测试](https://github.com/moby/moby/blob/4c9b3b011ae4c30145a7b344c870bdda01b454e2/integration-cli/docker_cli_run_unix_test.go#L884) 实测 unshare 失败。通用运行时权限超出本项目所需。检索时主线 21e3f5ed，已有后续合并。
- Playwright v1.50.1 的 [Chromium 启动](https://github.com/microsoft/playwright/blob/dbc685ca98bf937a318f36b0de9ed6e48dac2db5/packages/playwright-core/src/server/chromium/chromium.ts#L318) 需显式启用沙箱，[启动测试](https://github.com/microsoft/playwright/blob/dbc685ca98bf937a318f36b0de9ed6e48dac2db5/tests/library/browsertype-launch.spec.ts) 验证浏览器生命周期，但不足以证明内核隔离。[容器策略](https://github.com/microsoft/playwright/blob/dbc685ca98bf937a318f36b0de9ed6e48dac2db5/utils/docker/seccomp_profile.json#L57) 放行 setns 等，不采用。主线 0b42939e 有后续服务端校验修复。
- 沿用本项目默认拒绝、受限 clone/unshare、嵌套 PID、额外过滤器、非特权网络隔离和现有镜像。仅在独立配置加入 AMD64 ABI 等效调用。无需额外服务或依赖，不引入上游代码。真实容器和目标来宾分别验收，不能启动或隔离证据不足均停止切换。以上版本用于对比，未判断为当前安全更新版本。

## 当日验收及未完成条件

- 主线 home-dev，交付 16 的 f997154e。对比 0c224638 到主线的后端、Web 源码和 Dockerfile 无差异。沿用既有候选并从其构建离线 playback API，未覆盖原 TEST。生产源 17:09 九服务健康，采集器重启 0，当时四类保护为空。未停源，未启用目标。
- home-dev 非特权无网络只读容器，采集器 b9d7d70b00ae。拒绝额外 mount 命名空间，Chromium 沙箱开启，1 浏览器、3 渲染进程的嵌套 PID、额外过滤器、NoNewPrivs 和零有效权限通过。Python 导入授权入口并用 subprocess 执行 FFmpeg 到 FFprobe 合成音频成功。额外 sh 管道报 Cannot fork，未据此开放 fork/vfork，生产命令与健康检查必须用实际入口复验。
- Windows 核对 HS-Prod 的 PG17.12、vector 1.0.0 独立合成库恢复、向量检索、索引与密文探针。未证明真实业务库可切换。尚需来宾实测、加密机外恢复、全部媒体校验、配置和凭据可用性、回退及录制与在途复查。Windows 系统映像 IMAGE01 暂停。HS-18 并行观察不阻塞本次迁移。
- 可移除目录的条件包括归档 Git 历史、stash、旧树及未提交工作，保留独立回退资料，解除本机计划任务和路径依赖，Windows 自行完成开发、CI、TEST 和发布演练。可停本机 Docker 还需确认 Windows 唯一生产业务、私网入口、备份与监控均独立运行。保留原件，不用实际删除或关停 Docker 来试错。
