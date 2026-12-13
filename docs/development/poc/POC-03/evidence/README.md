# POC-03 证据索引

- `stage-a-summary.json`：阶段A离线检查和真实能力阻塞汇总。
- `container-summary.json`：非root、只读根、无网络容器中的 Ruff/mypy/pytest 和契约结果。
- `browser-smoke.json`：Playwright/Chromium sandbox 本地内容启动证据。
- `offline-contract-results.json`：两个平台 Fake Adapter、错误、链接和矩阵结果。
- `bilibili.capability-matrix.*`、`douyin.capability-matrix.*`：独立平台能力矩阵；真实能力为 BLOCKED/NOT_TESTED。
- `reference-audit.json`：三个参考仓库的 license/复用门禁。
- `image-environment.json`：Pinned base、镜像 ID、Python/Playwright/Chromium 版本。
- `real-authorization-blocker.json`：阶段B缺失授权字段和阻塞原因。
- `pytest.txt`、`ruff*.txt`、`mypy.txt`：容器内原始工具输出。
- `host-code-checks.txt`、`contract-regression.txt`、`commands.txt`：宿主回归和命令记录。
- `security-scan.txt`：可执行代码的 shell/TLS/sandbox/secret 模式扫描。
- `container.stdout.log`、`container.stderr.log`：容器运行日志。
- `MANIFEST.sha256`：除清单自身外的证据 SHA-256。

本目录不包含真实 Cookie、二维码、授权 URL、平台响应或付费 AI 输出。
