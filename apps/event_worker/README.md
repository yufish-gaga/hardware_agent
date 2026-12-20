# event_worker

Week 5 已实现 CanonicalLog → CandidateEvent → Incident 编排。它复用 Log Worker 进程，避免为
演示规模提前拆微服务；整条证据链与 ingestion 成功状态在同一数据库事务中提交。

Week 7 在同一编排中加入 CandidateEvent TTL 去重，并把裁剪后的 CanonicalLog 交给关联器完成
冲突分析；持久化时更新合并后的事件证据，不保存重复候选事件。

2026-10-12：EventPipeline 只执行确定性检测、去重关联和规则结论。模型研判已移到独立诊断 Worker；状态读写与日志完成共用日志处理事务。
