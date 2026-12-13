# 最终轮技术资料

2026-12-13 查阅公开文档（设计依据，不代表已进行实测）。此前平台和 AI 供应商资料沿用各领域文档，正式接入前重新确认接口和权限。

- Docker Compose 启动顺序及依赖健康：<https://docs.docker.com/compose/how-tos/startup-order/>
- Compose Specification：<https://github.com/compose-spec/compose-spec/blob/main/spec.md>
- Playwright Python 容器、非root及浏览器 sandbox：<https://playwright.dev/python/docs/docker>
- PostgreSQL 17 一致性 dump 与快照：<https://www.postgresql.org/docs/17/app-pgdump.html>
- PostgreSQL 17 恢复：<https://www.postgresql.org/docs/17/app-pgrestore.html>
- Codex 仓库指令及迭代开发：<https://developers.openai.com/cookbook/examples/codex/iterating-development-workflows-with-codex>

用户指定三仓库的固定 commit、许可证、依赖、SBOM 和风险见 `docs/architecture/capture-references.md` 与 `docs/development/poc/POC-00/`。不得将 README、成功测试或静态检查视作真实平台功能已验证；当前禁止整体复制任一仓库。
