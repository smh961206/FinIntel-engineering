# 仓库体积与冗余检查

在仓库根目录运行[检查脚本](../../scripts/repo_audit.py)。默认读取 HEAD 和最近 5 个首父链快照，不扫描工作区、暂存区或未跟踪文件。以下第二条只列出相对上一个提交新增的候选。

```sh
backend/.venv/bin/python -B scripts/repo_audit.py
backend/.venv/bin/python -B scripts/repo_audit.py --history 10 --since HEAD~1 --json
```

- 用 `--ref <本地提交>` 指定检查对象。浅克隆只统计已有提交，只有一个快照时无法计算增减。使用 `--since` 需要本地已有基线提交。脚本不拉取历史。
- 每个快照按 Git 记录的普通文件原始字节计量，同内容多份分别计入。全仓、`docs/` 和全仓 Markdown 的统计范围有重叠。磁盘缓存、Git 对象压缩及工作树占用不在此统计内。
- 重复文件以 Git 对象 ID 分组，跳过空文件、目录占位和已归档证据。迁移、POC 和独立构建可能需要相同文件。
- 检查 `backend/src/` 的 Python 导入及 `apps/web/src/` 的相对导入，从启动配置、迁移、脚本和 Web 入口追踪引用。分别列出仅测试可达的模块、未找到入口的模块及未解析的 Web 相对引用。动态加载、类型声明、别名、注释或拼接路径可能漏报或误报。
- 候选仅用于人工复核，不自动删除或阻断 CI。先核对真实入口和版本依赖，再运行对应回归。[脚本测试](../../scripts/test_repo_audit.py)使用临时本地仓库。
