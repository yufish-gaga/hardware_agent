# web

Week 8 使用 FastAPI 直接提供无构建步骤的单页运维控制台，避免为演示版增加 Node/Streamlit 运行时。
启动 Compose 后访问 `http://localhost:8000/`。

页面每 5 秒读取现有 API，展示任务吞吐、解析成功率、P95、事故、模型 Token/费用、最近标准
日志和算子版本。支持暂停自动刷新、事故与日志筛选、通知确认和算子详情；事故面板展示根因、
CandidateEvent 时间线、冲突、建议操作、决策血缘和 CanonicalLog 原始证据，并可直接提交人工
确认、误报或根因修正。所有动态文本使用 `textContent` 写入 DOM，不把不可信日志内容拼接成 HTML。
