# POC-03 共同授权信封离线收口验证

- 日期：2026-12-14，Asia/Shanghai
- 授权引用：`poc03-common-20261214-01`
- 真实平台访问：无
- 付费接口调用：无

## Host 门禁

```bash
cd poc/POC-03
.venv/bin/ruff check finintel_poc03 tests
.venv/bin/ruff format --check finintel_poc03 tests
.venv/bin/mypy --strict finintel_poc03 tests
.venv/bin/pytest -q
```

实际结果：

- Ruff check：PASS
- Ruff format：PASS
- mypy strict：PASS，34 个源文件
- pytest：`66 passed, 5 skipped, 15 subtests passed`
- 跳过项：5 个历史预算守卫 Playwright 用例；宿主 `.venv` 未安装对应 Chromium

## 隔离容器门禁

```bash
./scripts/poc03_offline_check.sh \
  /tmp/finintel-poc03-common-envelope-offline-20261214
```

实际结果：

- 容器：linux/arm64、UID/GID `10001:10001`、只读根、`network=none`
- Ruff、format、mypy：exit 0
- pytest：`71 passed, 15 subtests passed`
- Fake 契约、链接安全、能力矩阵和参考资料门禁：PASS
- 退出码：0

原始输出保留在临时目录：

- `/tmp/finintel-poc03-common-envelope-offline-20261214/container-summary.json`
- `/tmp/finintel-poc03-common-envelope-offline-20261214/pytest.txt`
- `/tmp/finintel-poc03-common-envelope-offline-20261214/ruff.txt`
- `/tmp/finintel-poc03-common-envelope-offline-20261214/mypy.txt`

## 安全门禁

当前 Dockerfile 的依赖图沿用已归档扫描结果：

- `docs/development/poc/POC-03/evidence/stage-b2-reauthorization/security-final-3/result.txt`
- `critical_high_findings=0`

本轮仅新增 POC-03 源码、测试和文档，未新增运行时依赖，也未修改基础镜像或 lockfile。
本轮未重新执行 Docker Scout，因为该动作会把本地镜像元数据发送到第三方 SaaS；本轮授权
只覆盖真实平台采集，不覆盖该数据外发。
