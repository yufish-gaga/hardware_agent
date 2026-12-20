# agent_b

Week 5 已实现基于 Evidence Pack 的 LangGraph 研判。模型只接收窗口内的 CandidateEvent 与
CanonicalLog；根因引用不属于当前 Evidence Pack 时拒绝模型结果，并生成确定性规则版 Incident。

Week 7 的模型路径和规则降级路径共享 TTL 去重、五类冲突分析和通知策略，避免模型不可用时行为
退化为另一套语义。

2026-10-12：Agent B 由独立诊断进程消费证据快照。EvidencePack 可带版本化知识；事件与知识引用分离，并校验内容、设备范围和留出限制。Prompt 2.0 使用有限建议代码，模型自评分与未校准策略评分分开。真实 RAG 效果待评测，见 [演示指南](../../docs/demo/python-rag-demo.md)。
