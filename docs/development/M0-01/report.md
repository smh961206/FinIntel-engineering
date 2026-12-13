# M0-01 Monorepo、依赖锁定及基础工程实施报告

- 任务：M0-01
- 日期：2026-12-13
- 实施基线：`4648f2802a297e24396f72604ff0878dfa747bef`
- 关联架构：ARCH-01～03、ARCH-07～08、ARCH-14、ARCH-72、ARCH-77、ARCH-80、ARCH-83
- 验收：DEP-01、SEC-10
- 授权范围：本地文件、公开包注册表、公开漏洞数据库、本地 Docker 构建与 loopback 冒烟
- 明确未做：正式数据库迁移、业务 API、认证、真实平台采集、AI/金融/搜索请求、真实付费调用

## 1. 结论

M0-01 的基础工程交付已完成：

- 建立 `backend/` 与 `apps/web/`，提供 Python 3.12、React、TypeScript、Vite、
  Ruff、mypy strict、pytest、ESLint、Prettier、Vitest 和构建入口。
- `backend/uv.lock` 与 `apps/web/pnpm-lock.yaml` 可冻结安装。
- Procrastinate 精确锁定 `3.12.0`；POC-02 的真实 PG17 证据继续支持它作为候选执行器。
- 六个基础镜像使用多架构 manifest digest；amd64/arm64 子 digest 分开记录。
- 本机 linux/arm64 的 runtime、collector 和 web 三目标实际构建、运行和冒烟成功。
- 生成依赖审计、许可证清单和 CycloneDX 1.5 SBOM，建立固定 commit 的 GitHub Actions。
- 三组原有离线契约测试再次通过；全部设计、OpenAPI、SQL、Prompt、Schema、DAG 与 POC
  证据未删除或改写。

M0-01 不能标记为 `passed`：SEC-10 要求 high/critical 可利用漏洞阻断，而最终 arm64
镜像仍存在未修复项。任务状态保留 `blocked`，不能据此解除 M0-02 的安全门禁。

| 验收 | 状态 | 证据 |
|---|---|---|
| DEP-01 | `passed_for_linux_arm64_scope` | 依赖/工具/宿主/镜像 digest 明确；锁定安装、三目标构建、运行冒烟和离线入口可复跑。AMD64 只记录 manifest，未运行 |
| SEC-10 | `blocked` | 三个最终镜像均有 high/critical 扫描结果；上游源码复用门禁仍阻断 |

## 2. 工程结构

```text
backend/
  pyproject.toml
  uv.lock
  src/finintel/
  tests/
apps/web/
  package.json
  pnpm-lock.yaml
  src/
  tests through Vitest
.github/workflows/ci.yml
deploy/docker/
  backend.Dockerfile
  web.Dockerfile
docs/development/supply-chain/
Makefile
```

后端应用只提供可导入的 FastAPI app factory，不发布业务端点或伪健康接口。队列模块只构造
Procrastinate/Psycopg 连接器，不连接数据库，也不替代后续 Task/Outbox/fence 实现。
前端只构建基础页面，不宣称任何产品功能已实现。

## 3. 依赖与锁定

| 项目 | 锁定结果 |
|---|---|
| Python | `3.12.12`，`requires-python >=3.12,<3.13` |
| FastAPI | `0.168.0` |
| Pydantic | `2.14.4` |
| SQLAlchemy | `2.1.10` |
| Alembic | `1.20.1` |
| psycopg | `3.3.10` |
| Procrastinate | `3.12.0` |
| Playwright | `1.66.0` |
| Node | `22.22.0` |
| pnpm | `10.28.2` |
| React / React DOM | `19.3.1` |
| Vite | `8.4.2` |
| TypeScript | `6.0.3` |
| ESLint / TypeScript ESLint | `10.17.0` / `8.75.0` |
| Vitest | `5.1.2` |

首次解析为 TypeScript `7.0.2` 时，`typescript-eslint 8.75.0` 的 peer 范围要求
`<6.1.0`。已改为 `6.0.3` 并重新生成锁文件，不以 peer warning 掩盖不兼容。

Python 审计依赖为 80 个、Node 审计依赖为 202 个（包含审计元数据计数），当前已知漏洞均为
0。Procrastinate 的运行时、事务边界和故障语义继续引用 POC-02 的真实 PG17 报告；M0-02
仍需实现正式迁移与角色授权。

## 4. 镜像锁定

顶层多架构 digest 与子 digest 完全分开记录于
[`supply-chain/images.yaml`](../supply-chain/images.yaml)。部署文件使用顶层 manifest
digest，不能把子 digest 当作可移植 tag 引用。

| 基础镜像 | 顶层 digest 状态 | arm64 实际构建 |
|---|---|---|
| `python:3.12.12-slim-trixie` | 已锁定 | 是 |
| `ghcr.io/astral-sh/uv:0.9.27` | 已锁定 | 是，作为构建工具 |
| `node:22.22.0-bookworm-slim` | 已锁定 | 是 |
| `nginxinc/nginx-unprivileged:1.30.6-alpine` | 已锁定 | 是；层内安全更新后运行 1.30.9 |
| `pgvector/pgvector:pg17` | 已锁定 | 是，继续引用 POC-02 运行证据 |
| `mcr.microsoft.com/playwright/python:v1.66.0-noble` | 已锁定 | 是 |

本机最终镜像：

| 镜像 | linux/arm64 本地 ID | 大小 |
|---|---|---:|
| backend | `sha256:f3b1c4da9610aa4f4821cf57a11f3debfb58ad592633659eb88af2228da5064c` | 1.06 GiB |
| collector | `sha256:6ed913e75aeb65d04552a6324b8aa9d0667b7f79e9379a5f95a903c24762fd57` | 3.72 GiB |
| web | `sha256:9b407201317b8d3ec58e62dfd8c60fd1bd2b7a76bcb461cd4427edf999919bb4` | 108.6 MiB |

Collector 的实际 Chromium 版本为 `160.0.8195.19`。冒烟在非 root、`cap-drop ALL`、
`no-new-privileges` 下实际启动 Chromium，没有关闭 sandbox。

## 5. 统一命令与测试结果

| 命令 | 退出码 | 结果 |
|---|---:|---|
| `make check` | 0 | Ruff、Prettier、ESLint、mypy strict、pytest、Vitest、TypeScript 全部通过 |
| backend pytest | 0 | 6 passed |
| frontend Vitest | 0 | 1 passed |
| `validate_ai_contracts.py` | 0 | 32 schemas、24 templates、14 tools、18 fixtures |
| `validate_runtime_contracts.py` | 0 | 107 paths、121 operations、111 schemas、14 workflows、116 nodes |
| `validate_final_design.py` | 0 | Docker 结构、任务 DAG、验收映射静态检查通过 |
| `make supply-chain` | 0 | 依赖审计、许可证策略、两份 CycloneDX SBOM 通过 |
| `docker compose --env-file .env.example config --quiet` | 0 | 配置可解析，使用锁定 digest |
| `make images`（linux/arm64） | 0 | runtime、collector、web 三目标构建成功 |
| `make smoke-images` | 0 | 后端导入、Chromium sandbox、FFmpeg、psql 17、只读 Nginx 均通过 |

`make check` 只证明离线契约与静态 lint，不替代官方 OpenAPI 验证器、数据库执行、真实
OAuth/API、平台条款检查或发布验收。

供应链生成连续执行两次后，所有报告文件的 SHA-256 完全一致；Python SBOM 的 uv
时间戳/随机 serial 与 Web 许可证的本机路径均已规范化。

## 6. 供应链报告

生成入口：

```sh
make supply-chain
```

实际产物：

- [`reports/python-audit.json`](../supply-chain/reports/python-audit.json)：80 个依赖，0 漏洞。
- [`reports/node-audit.json`](../supply-chain/reports/node-audit.json)：202 个审计依赖，0 漏洞。
- [`reports/python-licenses.csv`](../supply-chain/reports/python-licenses.csv)：80 个包。
- [`reports/node-licenses.json`](../supply-chain/reports/node-licenses.json)：锁文件全部 201 个包，
  跨平台可选二进制也纳入；无本机绝对路径。
- [`reports/backend.cdx.json`](../supply-chain/reports/backend.cdx.json)：80 个 Python 组件。
- [`reports/web.cdx.json`](../supply-chain/reports/web.cdx.json)：201 个 Node 组件。

`pip-audit -r` 再次触发本机 `ensurepip` SIGABRT；替代使用
`pip-audit --local --skip-editable` 审计由 `uv.lock` 安装的全部第三方包。带哈希
requirements 仍作为闭包证据保存。`cyclonedx-npm` 不能可靠遍历 pnpm 工作区，已改为直接解析
`pnpm-lock.yaml` 并经单元测试的确定性 CycloneDX 生成器。

## 7. 镜像漏洞门禁

Docker Scout 1.28.0 对实际 linux/arm64 交付镜像进行 high/critical 扫描：

| 镜像 | 初扫 | 修复后 | 主要遗留 |
|---|---|---|---|
| backend | 48 | 7 high / 0 critical | Debian 尚无修复的 expat 5、perl 1、speex 1 |
| collector | 12 | 11 high / 1 critical | Playwright 基础层内嵌旧 Python SBOM 记录 11 high/1 critical；GStreamer 1 high 未修复 |
| web | 52 | 2 high / 0 critical | Alpine 仓库尚未发布 musl、busybox 修复 |

修复过程中已应用 Debian/Ubuntu/Alpine 安全更新，并把 Nginx 1.30.6 升级到 1.30.9，
移除了本页面不需要的 Nginx 扩展模块。扫描结果未达到 SEC-10 的发布门槛，故：

- 不得把 M0-01 或 SEC-10 标记为通过；
- 不得声称镜像可发布或生产可用；
- 如后续要接受例外，必须有 ADR、责任人、到期日、可利用性评估和替代缓解；
- 下一次复扫必须基于同一镜像 ID 或明确记录的新镜像 ID。

## 8. CI

[`\.github/workflows/ci.yml`](../../../.github/workflows/ci.yml) 包含：

- 固定版本 Node/Python 安装与冻结锁文件检查；
- Trivy secret scan；
- `make check` 与 `make supply-chain`；
- 生成报告漂移检查；
- PR 依赖审查；
- amd64 三镜像构建、运行冒烟、high/critical 扫描与门禁。

所有 Actions 均固定到 40 位 commit SHA，来源、版本及许可证见
[`supply-chain/ci-actions.yaml`](../supply-chain/ci-actions.yaml)。本任务没有把工作流运行
到远程 GitHub runner，因此 amd64 CI 结果仍未验证。

## 9. 第三方复用与 SEC-10

本任务未复制 `douyin-monitor`、`bili-video` 或 `DouyinLiveRecorder` 的源码，也未继承其
依赖体系。

- `douyin-monitor` 仍无正式 LICENSE，继续阻断；
- `bili-video` 的 critical/high 旧依赖体系继续阻断；
- `DouyinLiveRecorder` 的不安全 TLS、Cookie 和 shell 入口不进入正式工程；
- 新增第三方代码仅为锁文件中的公开包与固定 SHA 的 CI Actions，均已生成来源/版本/许可证
  清单或条目。

## 10. 失败与修正记录

1. TypeScript 7 与 `typescript-eslint` peer 冲突：固定 TypeScript 6.0.3 后通过。
2. `pip-audit -r` 的临时 venv 触发 `ensurepip` SIGABRT：改用本地锁定环境审计。
3. `cyclonedx-npm` 在 pnpm 项目执行 npm tree 时误报大量缺失：改为锁文件解析器并加测试。
4. 首次 Debian apt 下载网络超时：加入 BuildKit package cache 与五次重试后成功。
5. Nginx 独立冒烟因 `api` upstream 不可解析退出：仅对冒烟容器增加 loopback 主机映射，
   未创建伪 API。
6. 初扫发现大量可修复系统包：执行构建期安全升级并复扫，未隐藏或忽略 high/critical。

## 11. 回滚与未测

- 代码回滚为撤销本任务提交；无生产数据库、用户数据或外部账号变更。
- 未创建正式 Alembic 迁移，POC-02 bridge revision 不作为生产迁移。
- 未运行 linux/amd64 构建或运行；只有 manifest 子 digest。
- 未运行 GitHub Actions；CI 是提交配置，不是通过证据。
- 未完成 72 小时、真实平台、真实浏览器登录、Read-only/权限全矩阵或备份恢复。
- 未运行 `docker compose up`；正式 migrate/recover/API/collector/worker 入口属于后续任务。

## 12. 下一任务

M0-01 的工程产物已就绪，但验收被 SEC-10 阻断。需要先更新基础运行时或取得有 ADR
记录的高危漏洞例外并完成镜像复扫，才可将 M0-01 标记通过并解除 M0-02 门禁。
