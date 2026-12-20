# infra

默认 Compose 仍只运行 Week 2 的 PostgreSQL 与应用主链路。

Week 9 的 Redpanda、ClickHouse 和 `stream-worker` 均放在 `streaming` profile 中，只有执行
`docker compose --profile streaming up` 时才启动。ClickHouse 表由 `clickhouse/init.sql` 初始化；
实验数据使用独立数据卷，不参与正式 API、审批、事故或通知路径。
