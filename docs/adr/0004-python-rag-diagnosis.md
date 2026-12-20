# ADR 0004：Python 独立诊断与可追溯知识检索

日期：2026-10-12。状态：实现完成；真实 PostgreSQL、Embedding、模型与部署验收待运行。

后续扩展已加入 Agent A 大文档检索、PDF/OCR 来源页码、中文 BM25、可选重排序/HNSW 和 RabbitMQ + Celery 消费。Incident 输出升级为 1.2，兼容读取 1.0/1.1。PostgreSQL 仍保存业务状态、租约与版本，默认部署模式不变。见 [扩展清单](../plans/python-rag-extensions-checklist.md) 和 [使用指南](../demo/python-rag-extensions.md)；下文保留首轮决策记录。

## 决策

保留 Python、现有 PostgreSQL 队列、解析器、Detector、关联引擎、LangGraph 和模型网关。日志进程不再导入或调用 Agent B。诊断进程消费持久化 `diagnosis_jobs`，模型 I/O 不持有机器人锁或数据库事务。

日志事务使用 `tenant_id + robot_id` 的 PostgreSQL transaction advisory lock；状态读取、Detector 推进、日志/事件写入、诊断任务创建及任务完成共用一个 SQLAlchemy Session。提交前检查认领代次、Worker 身份和租约。相同 raw ID 的重复提交不推进状态。SQLite 的进程内锁只用于单进程测试。

为了保持现有 TTL 去重、窗口结果和规则事故的立即可见性，日志事务暂时保留确定性的窗口关联和规则事故构建。诊断 Worker 使用该事故的不可变证据快照进行规则降级和模型研判。这是相对原计划职责图的一项明确调整：本轮隔离的是模型与检索慢路径，没有再次搬迁确定性关联算法。固定回放四组质量指标保持相同。

待处理的诊断按事故合并；运行中的快照不修改。证据升级时创建新版本任务。写回比较证据版本、反馈版本和租约代次，保留通知状态；有人工反馈或事故关闭时丢弃模型结果。任务及费用记录保留 `job_id:attempt`，不承诺模型调用 exactly-once。

## RAG 与人工反馈

知识保存在同一 PostgreSQL：文档、片段、索引任务。审核通过后才能索引；完整批次在一个事务中写入并切换文档的活动索引。重建失败保留旧活动索引。来源、行号、hash、设备范围和索引版本进入 EvidencePack，事件引用与知识引用分开。

小知识库使用精确错误码匹配和精确向量距离，采用 RRF 融合。租户、审核、型号、硬件、厂商、固件范围和历史案例排除条件先于召回。固件比较复用解析器的 SemVer 实现。不存在近似索引、中文全文分词或 reranker。

初始候选固定为 BGE-small-zh-v1.5 修订 `7999e1d`，512 维、归一化、带中文查询指令。Sentence Transformers 固定 `5.1.2`，通过 `rag` extra 安装；基础与所有 extras 通过 `uv.lock` 固定，导出 `requirements.lock` 供 Docker、pip 和 CI 使用。模型尚未在本项目真实语料上评测选优。单个模型副本和单线程执行器只在诊断/离线索引进程中加载。切分保留标题条目和原始行号，过长条目明确报错；编码器另检查真实 Token 长度，禁止静默截断。

人工纠正产生待审核案例，记录来源事故、反馈人、反馈时间和设备范围。审核后创建索引任务，由启用 RAG 的诊断 Worker 或离线命令索引。评测明确排除目标事故案例，提供独立留出查询与标签。演示知识是人工编写的模拟语料，不能作为真实厂商维保指令。

模型输出中的片段 ID、内容 hash、摘录、版本、设备范围和留出限制必须全部通过验证。应用策略评分与模型自评分分开；策略阈值 `.65` 是暂定的未校准阈值。结构化建议只映射人工检查和复核文案，未知动作需复核，无设备执行器。

## 部署与兼容性

Incident 新输出为 1.1，接受旧 1.0 数据并提供新增字段默认值；日志、事件和 ParserSpec 仍为 1.0。旧程序的严格 schema 不能直接读取新记录，因此不要把旧 Worker/API 直接连接到已升级的生产数据。

Compose 增加诊断服务，PostgreSQL 镜像固定为 `pgvector/pgvector:0.8.1-pg17`，使用全新的 `robolog-postgres-vector` 卷。原 `robolog-postgres` 卷保留，禁止就地换镜像启动旧卷。数据库副本的恢复和迁移验收尚未执行。默认关闭 RAG；开启前安装 extra、审核和索引，并运行集成与恢复测试。当前没有启动或升级现有部署。

P2 的首选回退是关闭 RAG，保留独立诊断任务与新增表。恢复重构前源码时，需要对应的数据库备份以及已演练的任务交接，不在升级后的数据上直接混跑两种 Worker。

## 验证边界

本地测试覆盖事务回滚、重复/乱序、认领代次、慢模型、过期结果和反馈保护，API 审核流程及非法知识引用。SQLite 和测试 Embedding 只证明契约与逻辑，不证明 PostgreSQL 锁行为、真实向量效果或硬件准确率。

真实 PG-vector 测试和 CI 服务已经提供，当前账户的 Docker socket 权限不足且 sudo 需要密码，尚未运行。真实模型消融、Embedding 选型与公平端到端性能报告也待运行。内存回放吞吐不能作为异步拆分的端到端提升。

依据：[pgvector 官方文档](https://github.com/pgvector/pgvector)、[BGE 模型修订](https://huggingface.co/BAAI/bge-small-zh-v1.5/commits/main)。
