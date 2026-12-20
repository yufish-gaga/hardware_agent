# observability

公共 OpenTelemetry 边界，负责 OTLP/HTTP exporter、FastAPI/httpx 自动埋点、跨任务表 Trace 上下文
恢复和 RoboLog 语义指标。业务代码只依赖本包，不直接依赖 Collector、Prometheus、Tempo、Loki
或 Grafana SDK。

`OTEL_EXPORTER_OTLP_ENDPOINT` 为空时所有 exporter 保持关闭；`make up-observability` 会注入
Collector 地址并启动完整本机演示栈。指标 label 必须是有限枚举，不得加入租户、机器人、日志、
任务或 correlation ID。
