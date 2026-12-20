# Week 10：OTel/Grafana 验收报告

## 实现范围

数据路径为：

```text
FastAPI / Log Worker
  └─ OTLP/HTTP (Trace + Metric + Log)
       └─ OpenTelemetry Collector
            ├─ Prometheus ─┐
            ├─ Tempo ──────┼─ Grafana
            └─ Loki ───────┘
```

已覆盖 FastAPI HTTP、httpx 模型请求、任务处理、ParserSpec 版本、检测、关联、Agent A/B Graph 和
模型 usage。API 将当前 `trace_id`/`span_id` 写入任务载荷，Worker 用它恢复父上下文，所以 API 与
异步处理位于同一条 Trace。Grafana 中可以从 Trace 按 Trace ID 跳到 Loki 日志。

语义指标包括接收任务数、任务处理耗时、CandidateEvent、Incident、Agent 运行结果、模型调用和
Token。任何可能无限增长的业务 ID 都没有进入 Metric label。

## 自动验收

```bash
make test-week10
```

测试验证：

1. 活动 Span 可生成固定长度的 W3C Trace/Span ID；
2. Worker Span 继承任务载荷中的远程 Trace 和父 Span；
3. Collector 同时存在 Trace/Metric/Log pipeline；
4. Grafana Dashboard、三种数据源和三条 SLO 告警均已纳入版本控制；
5. Dashboard 与告警不会使用租户、机器人或 correlation ID 作为 Metric label。

完整静态质量门禁仍运行 `make check`。

本次实现环境的实际结果（2026-10-09）：

- `make test-week10` 对应测试：3 passed；
- 全仓回归：67 passed；
- Ruff format/lint：passed；Mypy strict：passed（52 source files）；
- `docker compose --profile observability config --quiet`：passed；
- 当前执行环境无 Docker daemon socket 权限，因此未伪造容器启动成功记录；需在有 Docker 权限的
  主机执行下述手工验收。

## 手工验收

```bash
make up-observability
docker compose ps
# 向 http://localhost:8000/v1/logs 提交样例后等待约 10 秒
```

打开 `http://localhost:3000`，进入 `RoboLog Sentinel / OTel Overview`：

- Prometheus 面板应出现接收速率、失败率、P50/P95/P99、事件和 Agent 指标；
- Tempo 最近 Trace 应包含 HTTP server → `log_worker.process` → detect/correlate/Agent B；
- Loki 应能按相同 Trace ID 查询 Worker 日志；
- Prometheus `/alerts` 应加载三个 `robolog-slo` 规则。

## 已知边界

- 这是本机演示栈，Grafana 匿名只读访问不能用于公网；
- 未配置采样策略，校招规模默认全量采样；生产环境需按错误/延迟做 tail sampling；
- 未配置 Alertmanager，规则状态可查询但不会发送值班通知；
- 遥测后端单副本且仅保留本地卷，不宣称高可用或长期归档；
- 当前自动测试验证配置和上下文传播；真实容器镜像启动仍需要本机 Docker 与网络。
