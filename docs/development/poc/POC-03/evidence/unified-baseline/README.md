# POC-03 统一基线回归证据

本目录记录 POC-03 Stage B1 在 FinIntel 统一 master 基线上的重新验证，只访问
`127.0.0.1` 合成服务和 Docker 内部网络。

- `host-code-checks.txt`：主机 Ruff、format、mypy strict 和 pytest 摘要。
- `container/`：最终 `network=none`、只读根、Chromium sandbox 容器结果。
- `budget-container/`：299 次预占后新容器只允许最后 1 次请求的持久账本证据。
- `pre-fix-attempt/`：首次容器回归因过窄时序断言失败的原始输出，保留用于审计。
- `summary.json`：机器可读汇总。

最终 POC-03 测试镜像为
`finintel-poc03:unified-20261214-r2@sha256:774abd4de624eb66915d5dcb921af734e645e803de26f1cc121afb8e50473802`。
