# POC-03 Stage B1 证据索引

- `test-summary.json`：机器可读的最终测试汇总和 POC 状态。
- `fault-injection-matrix.md`：逐项故障注入条件和结果。
- `offline-container/`：`network=none` 容器原始 pytest/Ruff/mypy 输出。
- `host-code-checks.txt`：最终主机 Ruff/mypy/pytest 原始输出。
- `container-restart/`：299次预占后新容器并发申请最后额度的账本、服务器计数和结果。
- `security/`：最终 linux/arm64 镜像 High/Critical SARIF 和镜像 ID。
- `budget-cli-evidence.json`：显式创建、查看和撤销离线授权的结果。
- `stage-b2-b3-authorization-template.yaml`：等待用户填写的新授权机器模板。
- `cleanup.txt`：容器和内部网络无残留检查。
- `contract-regression-clean-worktree.txt`：隔离于并行 M0-03 未提交文件的原有离线契约结果。
- `contract-current-worktree-conflict.txt`：当前共享工作树受并行 M0-03 影响的原始失败日志。
- `MANIFEST.sha256`：本目录证据哈希。

本目录不包含真实平台请求、Cookie、二维码、签名 URL、密钥或媒体内容。
