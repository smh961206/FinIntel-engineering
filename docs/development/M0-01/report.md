# M0-01 Monorepo、依赖锁定及基础工程实施报告

- 任务：M0-01
- 日期：2026-12-13
- 初次实施基线：`4648f2802a297e24396f72604ff0878dfa747bef`
- 供应链续作基线：`07642f673c6a7077d35aa7f48e742899e656da1c`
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

M0-01 在 linux/arm64 当前范围内标记为 `passed`。最终三个运行镜像的 Critical/High 均为 0，
`make security-gate` 在未使用风险例外或 VEX 的情况下通过；镜像 Digest、扫描器版本和完整
SARIF 已绑定。linux/amd64 未实际构建或运行，继续作为后续验证项，不以 manifest 存在代替
运行证据。

| 验收 | 状态 | 证据 |
|---|---|---|
| DEP-01 | `passed_for_linux_arm64_scope` | 依赖/工具/宿主/镜像 digest 明确；锁定安装、三目标构建、运行冒烟和离线入口可复跑。AMD64 只记录 manifest，未运行 |
| SEC-10 | `passed_for_current_arm64_image_set` | 三个最终镜像为 0 Critical/0 High；完整 SARIF、Digest 绑定 manifest、许可证、SBOM 和固定 SHA Actions 齐备；未复用受阻断上游源码或依赖 |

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
| 开发 Python | `3.12.12`，`requires-python >=3.12,<3.13` |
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
| 最终 backend Python | `3.12.3`（Ubuntu `python3.12=3.12.3-1ubuntu0.18`） |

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
| `ubuntu:24.04` | 已锁定；系统 Python 动态链接修补后的 `libexpat1` | 是 |
| `ghcr.io/astral-sh/uv:0.9.27` | 已锁定 | 是，作为构建工具 |
| `node:22.22.0-bookworm-slim` | 已锁定 | 是 |
| `alpine:3.25` + `nginx=1.30.9-r0` | 已锁定；musl 1.2.6-r7、BusyBox 1.38.0-r9 | 是 |
| `pgvector/pgvector:pg17` | 已锁定 | 是，继续引用 POC-02 运行证据 |
| `mcr.microsoft.com/playwright/python:v1.66.0-noble` | 已锁定 | 是 |

本机最终镜像：

| 镜像 | linux/arm64 本地 ID | 大小 |
|---|---|---:|
| backend | `sha256:e56bb02e396899c7d1d66b548c7f3c74022cc8f4adaa179e5780a2e9c3b447f5` | 347.8 MiB |
| collector | `sha256:9f283e1789b0eb93801ba6845bb97d9c67c97bca5fd12aaab5274ab5d26f7c36` | 3744.2 MiB |
| web | `sha256:d1d10c3912e8e13ec0316c0bcfe1127ab7321f9de8d7e340efb7d609fc80e066` | 19.7 MiB |

Collector 的实际 Chromium 版本为 `160.0.8195.19`。冒烟在非 root、`cap-drop ALL`、
`no-new-privileges` 下实际启动 Chromium，没有关闭 sandbox。

## 5. 统一命令与测试结果

| 命令 | 退出码 | 结果 |
|---|---:|---|
| `make check` | 0 | Ruff、Prettier、ESLint、mypy strict、pytest、Vitest、TypeScript 全部通过 |
| backend pytest | 0 | 14 passed |
| frontend Vitest | 0 | 1 passed |
| `validate_ai_contracts.py` | 0 | 32 schemas、24 templates、14 tools、18 fixtures |
| `validate_runtime_contracts.py` | 0 | 107 paths、121 operations、111 schemas、14 workflows、116 nodes |
| `validate_final_design.py` | 0 | Docker 结构、任务 DAG、验收映射静态检查通过 |
| `make supply-chain` | 0 | 依赖审计、许可证策略、两份 CycloneDX SBOM 通过 |
| `docker compose --env-file .env.example config --quiet` | 0 | 配置可解析，使用锁定 digest |
| `make images`（linux/arm64） | 0 | runtime、collector、web 三目标构建成功 |
| `make smoke-images` | 0 | backend 导入、Chromium sandbox、Collector FFmpeg、只读 Nginx 均通过 |
| `make smoke-media` | 0 | H.264/AAC、HLS→MKV、PCM16 WAV、Chromium 播放/seek 通过 |
| `make scan-images` | 0 | 完整未过滤 SARIF + 镜像 Digest/架构绑定 manifest |
| `make security-gate` | 0 | 0 Critical/0 High，未使用例外或 VEX |

`make check` 只证明统一工程门禁，不替代官方 OpenAPI 验证器、数据库执行、真实
OAuth/API、平台条款检查或发布验收。

供应链生成连续执行两次后，所有报告文件的 SHA-256 完全一致；Python SBOM 的 uv
时间戳/随机 serial 与 Web 许可证的本机路径均已规范化。

`make release-check` 已按顺序执行全部工程、供应链、镜像、媒体、扫描和策略门禁并通过。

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

Docker Scout 1.28.0 对实际 linux/arm64 交付镜像进行完整未过滤扫描：

| 镜像 | 初扫 High/Critical | 最终 High/Critical | 最终 Medium/Low |
|---|---|---|---|
| backend | 7 / 0 | 0 / 0 | 39 / 5 |
| collector | 11 / 1 | 0 / 0 | 207 / 17 |
| web | 2 / 0 | 0 / 0 | 0 / 0 |

修复过程中：

- backend 改用 Ubuntu 系统 Python，使 `pyexpat` 动态链接安全回填的 `libexpat1`；
- 通用 runtime 移除 FFmpeg、psql、uv 和 Perl；
- Collector 删除 GStreamer Bad、全局 pip/virtualenv 和不需要的构建工具；
- Web 改用 Alpine 3.25 + Nginx 1.30.9。

最终策略门禁通过：[`security-gate-result.json`](../supply-chain/reports/security-gate-result.json)。
详细逐 CVE 状态见 [`cve-disposition.md`](cve-disposition.md)，前后对比见
[`remediation-comparison.md`](remediation-comparison.md)。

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
到远程 GitHub runner，因此 amd64 CI 结果仍未验证。Docker Scout 策略门禁已在本地 arm64
执行；CI 的直接 severity gate 继续作为独立防御层。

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
7. Debian base 的 expat/perl 与通用 runtime 中不需要的 FFmpeg/psql 形成攻击面：切换 Ubuntu
   系统 Python 并移除无关工具。
8. `python:3.12-alpine` 扫描为零高危，但 `pyexpat` 实际内嵌 expat 2.9.0；拒绝该假阴性。
9. Collector Python CVE 仅存在于 virtualenv 附带的旧 SBOM：删除最终镜像中不需要的
   pip/virtualenv，未直接把记录标记为忽略。

## 11. 回滚与未测

- 代码回滚为撤销本任务提交；无生产数据库、用户数据或外部账号变更。
- 未创建正式 Alembic 迁移，POC-02 bridge revision 不作为生产迁移。
- 未运行 linux/amd64 构建或运行；只有 manifest 子 digest。
- 未运行 GitHub Actions；CI 是提交配置，不是通过证据。
- 未完成 72 小时、真实平台、真实浏览器登录、Read-only/权限全矩阵或备份恢复。
- 未运行 `docker compose up`；正式 migrate/recover/API/collector/worker 入口属于后续任务。

## 12. 下一任务

M0-01 在 linux/arm64 范围内满足当前 DEP-01 和 SEC-10 策略，可解除 M0-02 对 M0-01 的
依赖。M0-02 仍需遵守 POC-02 的 DDL follow-up、正式迁移和角色最小权限要求；AMD64
验证仍属于后续双架构门禁。
