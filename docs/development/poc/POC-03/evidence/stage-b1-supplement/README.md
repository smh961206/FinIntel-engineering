# Stage B1 补充证据

- `checks.md`：仅补测本轮新增的缺失门禁。
- `summary.json`：机器可读结果。
- `host-code-checks.txt`：主机 Ruff/mypy/pytest 结果。
- `container/`：`network=none` 容器 Ruff/mypy/pytest 与 sandbox 原始输出。
- `container-restart/`：299次预占后新容器并发申请最后额度的结果。
- `security/`：最新镜像 High/Critical 扫描和镜像 digest。
- `stage-b2-authorization-template.yaml`、`stage-b3-authorization-template.yaml`：分阶段授权机器模板。
- `MANIFEST.sha256`：本目录证据哈希。

原有 Stage B1 证据仍位于 `../stage-b1/`，本轮未重复执行已经通过的完整历史测试矩阵。
