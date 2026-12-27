# 供应链基线（M0-01 / M0-02 / M0-03）

本目录记录 M0-01 至 M0-03 实际引入的依赖、镜像、CI 工具、许可证、SBOM 和漏洞扫描证据。

## 生成命令

```sh
make supply-chain
```

该命令从 `backend/uv.lock` 和 `apps/web/pnpm-lock.yaml` 生成：

- `reports/python-audit.json` 与 `reports/node-audit.json`：已知漏洞审计。
- `reports/python-licenses.csv` 与 `reports/node-licenses.json`：许可证清单。
- `reports/backend.cdx.json` 与 `reports/web.cdx.json`：CycloneDX 1.5 SBOM。
- `reports/python-audit-requirements.lock`：带哈希的 Python 审计依赖闭包。

`make image-sbom` 另行对四个最终 arm64 镜像生成 CycloneDX：

- backend
- collector
- web
- PG17 maintenance client

许可证策略允许 MIT/MIT-0、Apache-2.0（含 BSD 双许可）、BSD、ISC、MPL-2.0、PSF、BlueOak、
CC-BY/CC0 及未修改动态链接的 LGPL-3.0 依赖。未知或未审查许可证使命令失败。

## Python 审计替代路径

`pip-audit -r` 在本机 CPython 临时环境创建时触发 `ensurepip` SIGABRT，POC-00
已记录同类问题。M0-01 改用 `pip-audit --local --skip-editable`，审计由
`uv.lock` 精确安装的全部第三方环境，并保留带哈希 requirements 作为闭包证据。
本地项目 `finintel` 没有发布版本元数据，因此跳过它本身，不跳过第三方依赖。

## 镜像与扫描

- 基础镜像顶层多架构 digest 与 amd64/arm64 子 digest 见 `images.yaml`。
- 实际构建与冒烟只在本机 Apple M2 `linux/arm64` 执行。
- `make scan-images` 使用 Docker Scout 1.28.0 生成完整未过滤 SARIF，并写入绑定镜像
  Digest、架构、扫描器版本和报告 SHA-256 的 `scan-manifest.json`。
- `make security-gate` 按 `config/security/vulnerability-policy.yaml` 判定：
  Critical 和可修复 High 阻塞；无修复 High 只能使用逐项、30 天内、绑定精确镜像的
  项目负责人批准例外。
- `config/security/vex/approved/` 的 VEX 必须具备审核信息、精确组件/版本/镜像范围和
  可校验证据哈希；`proposed/` 不生效。
- `linux/amd64` 未在本任务实际运行；GitHub Actions 配置预留 amd64 构建与冒烟，
  但本提交没有 CI 运行结果，不能据此宣称已验证。

## 当前 SEC-10 结论

第三方源码复用门禁保持不变。`douyin-monitor` 缺少许可证，禁止复用其源码。
`bili-video` 存在已知漏洞的旧依赖体系仍禁止复用。

[第三方声明](../../../THIRD_PARTY_NOTICES.md)已登记 DouyinLiveRecorder 的
`src/ab_sign.py`（[MIT 许可](../../../licenses/DouyinLiveRecorder-MIT.txt)）。
[授权模块](../../../backend/src/finintel/auth/douyin_ab_sign.py)和
[POC-03 探针](../../../poc/POC-03/finintel_poc03/douyin_ab_sign.py)均含该文件的改编实现。

最终 arm64 镜像的完整扫描、镜像 Digest 绑定与独立策略门禁结果见
`reports/security-gate-result.json`。当前四个镜像均为 0 Critical、0 High，未使用风险
例外或 VEX。M0-02 维护客户端从官方 PostgreSQL server 镜像切换为最小 PG17 client，
修复前 4 Critical/52 High 的原始 SARIF、逐 CVE 矩阵和前后对比见
`docs/development/M0-02/`。M0-01 历史处置见对应报告，不由新结果覆盖。

M0-03 在完整 Fake Compose 启动后重新构建四个最终镜像，并以实际镜像 ID、大小、
Docker Scout 1.28.0 未过滤 SARIF 和 `scan-manifest.json` 更新本记录。当前锁定的
backend/collector/web/maintenance digest、构建环境和未验证的 amd64 范围见
`docs/development/M0-03/environment.yaml`；完整发布命令输出见
`docs/development/M0-03/evidence/release-check.txt`。
