# Diagnosis Worker

`robolog-diagnosis-worker` 独立消费 PostgreSQL `diagnosis_jobs`。任务快照保留事件、标准日志、hash、证据/反馈版本与 OTel 上下文。模型调用期间没有数据库事务或机器人锁，完成后检查租约、认领代次和版本；模型不可用降级为规则。

启用 RAG 时，单个 Embedding 副本用于查询和增量索引。索引由独立协程消费审核任务，所有计算都在后台执行器；离线首次索引应在开启查询前完成。更多步骤见 [演示指南](../../docs/demo/python-rag-demo.md)。
