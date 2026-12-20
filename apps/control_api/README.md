# control_api

Week 2～7 已实现 FastAPI 日志接入、标准化结果查询、ParserSpec 版本控制、Agent A 人工审批、
Incident 证据、反馈和通知 outbox 接口。`POST /v1/logs` 先把原始 JSON 与幂等键写入
PostgreSQL 任务表，再由 Log Worker 校验 `RawLogEnvelope` 并写入 `raw_logs`。这使得 Schema
不合法的日志也有可查询的任务 ID 和结构化失败原因。

主要接口：

- `POST /v1/logs`：提交日志，可选 `Idempotency-Key` Header；
- `GET /v1/ingestions/{job_id}`：查询处理状态及失败原因；
- `GET /v1/logs/{raw_log_id}`：查询已入库日志；
- `GET /v1/logs?tenant_id=...&robot_id=...`：分页查询；
- `GET /v1/canonical-logs`：查询标准化日志、解析状态和实际算子版本；
- `POST /v1/operators`、`GET /v1/operators`：注册不可变 ParserSpec 版本并查询注册表；
- `POST /v1/operators/{parser_id}/activate`：通过自测门禁后人工激活指定版本；
- `POST /v1/operators/{parser_id}/rollback`：恢复该解析器的上一激活版本；
- `POST /v1/operators/{parser_id}/versions/{version}/compare`：对固定原始日志离线比较新旧输出；
- `POST /v1/vendor-documents`：保存 Markdown/纯文本厂商文档和设备身份；
- `POST /v1/operators/generate`：启动 Agent A，校验后在人工审核节点中断；
- `GET /v1/operators/{run_id}/report`：查询 ParserSpec、字段证据、自测和修复报告；
- `POST /v1/operators/{run_id}/approve`：提交审批并恢复工作流，不自动激活算子；
- `GET /v1/incidents`、`GET /v1/incidents/{id}`：分页或按 ID 查询事故；
- `GET /v1/incidents/{id}/evidence`：查询 CandidateEvent 与 CanonicalLog 证据链；
- `POST /v1/incidents/{id}/feedback`：记录确认、误报或根因修正；
- `GET /v1/notifications`：按租户和状态消费持久化通知 outbox；
- `POST /v1/incidents/{id}/notifications/{channel}`：确认通知成功或失败；
- `GET /health/live`、`GET /health/ready`：容器健康检查。

OpenAPI 页面在 `http://localhost:8000/docs`。
