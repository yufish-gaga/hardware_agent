# Week 9：Redpanda + ClickHouse 独立实验

## 目标与边界

本实验回答一个窄问题：当 PostgreSQL 任务表开始出现积压或日志分析查询成为瓶颈时，
Redpanda + ClickHouse 路径能否复用现有确定性处理逻辑，并在同一固定回放集上保持输出一致。

- 默认主链路保持 `FastAPI → PostgreSQL 任务表 → Log Worker`，不被替换；
- 实验组件只在 Compose `streaming` profile 中启动；
- PostgreSQL 仍负责配置、审批、Incident 与通知，ClickHouse 只保存本次实验的原始日志、
  CanonicalLog、CandidateEvent 和处理失败；
- 本实验不声称完成生产级高可用、Schema Registry、多消费者水平扩展或跨存储事务。

## 数据流与幂等

```text
固定 raw_logs.jsonl
  → Redpanda robolog.raw.v1（key = tenant_id:robot_id）
  → stream-worker（ParserSpec + Detector）
  → ClickHouse raw_logs / canonical_logs / candidate_events / processing_errors
  → week9-comparison.md/json
```

Producer 在发布前按 `raw_log_id` 去重；Worker 只在 ClickHouse 批量写成功后提交 Consumer Offset。
若写成功后、提交 Offset 前进程失败，消息会再次处理。实验表因此使用
`ReplacingMergeTree` 和确定性 `raw_log_id` / `log_id` / `event_id` 排序键，报告查询使用 `FINAL`
消除这类重放重复。这是至少一次投递下的业务幂等演示，不是跨 Redpanda/ClickHouse 的
Exactly-once 承诺。

## 运行

需要 Docker Compose v2，并建议至少提供 4 GB 可用内存：

```bash
make up-streaming
make test-week9
make eval-week9
```

`make eval-week9` 会生成固定 Week 6 数据集，启动实验组件，再把报告写入
`evals/reports/week9-<UTC>/`。命令只在以下四项全部一致时返回成功：

1. 去重记录数；
2. 成功解析数；
3. CandidateEvent 数；
4. 所有 CanonicalLog 内容哈希的聚合摘要。

## 如何读性能数字

简单版指标来自已有的本机内存 ParserSpec + Detector 回放。流式版吞吐从开始发送到
ClickHouse 可查询全部记录为止；流式 P95 是消息发布到 Worker 完成解析/检测的延迟，不含
ClickHouse 插入确认。因此两列适合观察引入中间件后的开销和扩展边界，不应当作同等部署条件下
的数据库性能排行榜。

要做正式容量结论，仍需固定 CPU/内存/磁盘、预热轮次、消息大小、分区数、批大小、保留策略，
并分别压测稳定 PostgreSQL 端到端路径与流式路径。
