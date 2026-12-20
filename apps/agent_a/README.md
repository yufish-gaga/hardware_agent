# agent_a

Week 4 已实现“厂商文档 → ParserSpec → 校验/修复 → 人工审批”LangGraph 控制面。

工作流节点为 `generate → validate → repair（最多 2 次）→ register_draft → human_review`。
`validate` 同时检查 Pydantic Schema、ParserSpec 自测，以及每个提取字段的原文行号和精确引用。
人工审批使用 LangGraph `interrupt`/`Command`；生产环境使用 PostgreSQL checkpointer，测试使用
`InMemorySaver`。模型只输出结构化数据，没有工具、Shell 或算子激活权限。

模型通过 `ROBOLOG_MODEL_BASE_URL`、`ROBOLOG_MODEL_API_KEY`、`ROBOLOG_MODEL_NAME` 注入的
OpenAI-compatible chat-completions 接口接入。未配置模型时，原有日志数据面仍正常工作，生成接口
返回结构化 `503 AGENT_UNAVAILABLE`。
