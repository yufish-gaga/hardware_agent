# evals

`make eval-replay` 从 `datasets/configs/week6.json` 生成固定 100,800 条回放集，使用生产代码中的
ParserSpec 解释器、Detector 和 Correlator 计算指标，并把带数据集 SHA-256、环境、配置与
Git Commit（可用时）的报告写入 `evals/reports/<run-id>/`。

评测口径以 `PROJECT_PLAN.md` 第 26 节为准。`pipeline_benchmark.json` 是本机进程内非 LLM
回放结果，不等同于 HTTP/PostgreSQL 压测；`agent_b_eval.json` 默认验证确定性降级路径，因此
模型调用、Token 与费用均为真实的 0。在线控制台则从持久化的实际模型响应 usage 统计成本。

Week 7 报告在 `correlation_eval.json` 中增加 TTL 去重前后候选事件数与减少比例，并在
`agent_b_eval.json` 中同时报告根因 Top-1/Top-3。当前基准报告见
`evals/reports/week7-20261009T050658Z/`。
