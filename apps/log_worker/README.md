# log_worker

Week 2～3 已实现基于 PostgreSQL 任务表的确定性消费器。Worker 使用
`SELECT ... FOR UPDATE SKIP LOCKED` 领取待处理任务，通过共享 Pydantic 契约校验日志，并把
成功记录或结构化失败原因写回数据库。通过信封中的租户、厂商、硬件类型、型号、固件和内容类型
动态读取当前激活的 ParserSpec，以白名单解释器生成 `CanonicalLog`；切换或回滚版本无需修改
Worker。独立进程由 `robolog-worker` 启动；自动化测试可
启用同逻辑的嵌入式异步 Worker。

2026-10-12：日志事务现在同时提交 Detector 状态、日志、事件、规则事故和诊断任务；Worker 不再依赖或调用 Agent B，日志 succeeded 不表示模型诊断已完成。
