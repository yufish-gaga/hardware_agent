# ADR-0003：Week 10 选择 OpenTelemetry + Grafana

- 状态：已接受
- 日期：2026-10-09

## 背景

Week 10 只能在 OTel/Grafana、Canary/Shadow 和 rootless Docker 沙箱中选择一个。当前稳定链路已经
覆盖解析器版本回滚和 ParserSpec 白名单安全，最缺的是跨 API、任务表、Worker、检测和 Agent 的
统一诊断证据。仅靠数据库汇总页无法回答某一条日志慢在哪里，也不能把异常日志与调用链关联。

## 决策

选择 OpenTelemetry 作为业务代码唯一的遥测 API，以 OTLP/HTTP 发送 Trace、Metric 和 Log。
Collector 负责后端路由：Metric 到 Prometheus、Trace 到 Tempo、Log 到 Loki，Grafana 统一查询。
整套后端只在 Compose `observability` profile 中运行。

API 自动记录 HTTP Span，接收日志时把当前 Trace/Span ID 写入任务载荷；独立 Worker 恢复远程父
上下文，再创建解析、检测、关联和 Agent Span。Metric 仅使用结果、错误码、硬件类型、Agent、
Token 类型等有限枚举 label；设备、租户、任务和 correlation ID 只作 Trace 属性。

## 后果

- 默认部署不启动监控后端，`OTEL_EXPORTER_OTLP_ENDPOINT` 为空时 exporter 为 no-op；
- Grafana 自动配置数据源和 Dashboard，Prometheus 自动加载失败率、P95 与 Collector 告警；
- 单机本地栈用于工程验证，不具备长期保留、高可用、鉴权、告警通知路由或生产容量承诺；
- 本周不实现 Canary/Shadow 或 rootless Docker，避免三个方向都只做表面集成。
