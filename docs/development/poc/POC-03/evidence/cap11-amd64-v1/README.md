# CAP-11 linux/amd64 兼容性证据 V1

本目录记录 2026-12-14 在 arm64 Docker Desktop 主机上，通过 QEMU 仿真执行
linux/amd64 无网络容器的结果。未访问真实平台、Cookie、媒体或付费接口。

## 结果

- 构建目标：`linux/amd64`。
- 执行环境：Docker 主机 `linux/arm64`，QEMU 架构仿真。
- Ruff、format、mypy strict：通过。
- 容器 pytest：`206 passed, 17 subtests passed`。
- 容器：`network=none`、只读根、UID/GID 10001、Chromium sandbox 开启。
- 镜像：
  `finintel-poc03@sha256:a1029294cb1a5f19b8709e6c99e6d588449b1bf72f7b07f90adb7af1d87e7d8c`。
- Docker Scout：756 个包，High/Critical 为 0。

## 结论

linux/amd64 的功能兼容、依赖解析、Chromium 启动和容器安全配置通过仿真验证。

该结果不代表原生 amd64 性能、长时间稳定性或目标部署网络行为。真实平台浏览器后台网络
仍需新授权窗口；目标部署网络仍需用户提供实际环境。

命令和限制见
[`../../cap-11-security-validation.md`](../../cap-11-security-validation.md)。
