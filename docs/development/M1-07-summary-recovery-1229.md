# M1-07 整场总结和章节阅读恢复

2026-12-29。主责 M1-07，关联 M1-04、M1-11，验收 AT-005、UI-038、UI-042。先独立修复 Web 并在本机查看 27 日、29 日午场，再实现整场工作流与离线验证。产品侧新增付费限额 0 元，不做 A/B，不创建或发布提示词，不触发历史重算。开发侧可用额度不可见。

## 复现与前置对比

当前报告 V2 的 27 日 42 节和 29 日 32 节均无标准专题标签。旧展示把非空第一章当成整场导语，普通章节被跳过。用已发布报告在内存调用实际阅读函数，两场除导语外可读章节均为 0。29 日标题由章节词组拼出。重复现象涉及阅读、搜索、复制及依赖同一可读判定的入口。仅修正文展示，原始引用、摘录和任务版本保留。

2026-12-29 在 GitHub 按 fallback、pending_writes、ModelRetry 搜索，核对公开发布记录和固定提交。以下仅对比，不拷贝代码、不引入依赖。

|项目与版本记录|源码和测试|适用边界及选择|
|---|---|---|
|[react-markdown 10.1.0](https://github.com/remarkjs/react-markdown/releases)|[过滤保留子节点](https://github.com/remarkjs/react-markdown/blob/f9ca66ec73d218127bff56b41a583bba1fb96125/lib/index.js#L396-L414) 与 [测试](https://github.com/remarkjs/react-markdown/blob/f9ca66ec73d218127bff56b41a583bba1fb96125/test.jsx#L477-L491)|展示层分开判断容器和正文。沿用本地 React 结构化块，无需 Markdown 解析器。仅对通过原文和出处检查的章节恢复正文。|
|[LangGraph 1.3.6](https://github.com/langchain-ai/langgraph/releases)|[按任务定位恢复数据](https://github.com/langchain-ai/langgraph/blob/5069018864d5f07dd862dce5deceed63de5523da/libs/langgraph/langgraph/pregel/_algo.py#L1299-L1318) 与 [成功步骤不重发](https://github.com/langchain-ai/langgraph/blob/5069018864d5f07dd862dce5deceed63de5523da/libs/langgraph/tests/test_pregel.py#L1008-L1033)|保留已成功的独立步骤。复用当前任务、冻结输入和 PostgreSQL 检查点，不引入图运行时或默认重试。|
|[Pydantic AI 2.85.0](https://github.com/pydantic/pydantic-ai/releases)|[校验失败占用修复次数](https://github.com/pydantic/pydantic-ai/blob/3ab4894bcb9284157f2c81db196d73a69d3de374/pydantic_ai_slim/pydantic_ai/_agent_graph.py#L9326-L9341) 与 [校验器上限](https://github.com/pydantic/pydantic-ai/blob/3ab4894bcb9284157f2c81db196d73a69d3de374/tests/test_agent.py#L596-L625)|只修正具体错误，已通过字段不得被无关改写。本地还要在概览和详述间共享上限，沿用现有模型注册、预算及未知费用阻断。|
