# M0-01 供应链基线

本目录记录 M0-01 实际引入的依赖、镜像、CI 工具、许可证和漏洞扫描证据。

## 生成命令

```sh
make supply-chain
```

该命令从 `backend/uv.lock` 和 `apps/web/pnpm-lock.yaml` 生成：

- `reports/python-audit.json` 与 `reports/node-audit.json`：已知漏洞审计。
- `reports/python-licenses.csv` 与 `reports/node-licenses.json`：许可证清单。
- `reports/backend.cdx.json` 与 `reports/web.cdx.json`：CycloneDX 1.5 SBOM。
- `reports/python-audit-requirements.lock`：带哈希的 Python 审计依赖闭包。

许可证策略初始允许 MIT、Apache-2.0、BSD、ISC、MPL-2.0、PSF、BlueOak、
CC-BY/CC0 及未修改动态链接的 LGPL-3.0 依赖。未知或未审查许可证使命令失败。

## Python 审计替代路径

`pip-audit -r` 在本机 CPython 临时环境创建时触发 `ensurepip` SIGABRT，POC-00
已记录同类问题。M0-01 改用 `pip-audit --local --skip-editable`，审计由
`uv.lock` 精确安装的全部第三方环境，并保留带哈希 requirements 作为闭包证据。
本地项目 `finintel` 没有发布版本元数据，因此跳过它本身，不跳过第三方依赖。

## 镜像与扫描

- 基础镜像顶层多架构 digest 与 amd64/arm64 子 digest 见 `images.yaml`。
- 实际构建与冒烟只在本机 Apple M2 `linux/arm64` 执行。
- `reports/image-scans/*.sarif.json` 是 Docker Scout 对实际 arm64 交付镜像的
  high/critical 扫描结果。发现项不会因文件存在而被视为通过。
- `linux/amd64` 未在本任务实际运行；GitHub Actions 配置预留 amd64 构建与冒烟，
  但本提交没有 CI 运行结果，不能据此宣称已验证。

## 当前 SEC-10 结论

第三方源码复用门禁继续阻断：`douyin-monitor` 无 LICENSE，`bili-video` 的旧依赖
漏洞体系被禁止复用。本项目未复制三者源码或依赖体系。

最终 arm64 镜像仍存在 high/critical 项，因此 SEC-10 未通过。详见
`docs/development/M0-01-report.md` 的分类、修复动作及遗留项。
