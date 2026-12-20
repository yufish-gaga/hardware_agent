# Python + RAG 渐进重构计划

日期：2026-10-12。状态：原始评估与设计；核心代码已按模块实施，外部验收仍待运行。实施进度见 [清单](python-rag-refactor-checklist.md)，职责调整与验收边界见 [ADR 0004](../adr/0004-python-rag-diagnosis.md)。

后续实施状态（2026-10-12）：用户已授权推进本文首版暂缓的 Agent A 大文档检索、PDF/OCR、中文词项召回/重排序/HNSW 与 RabbitMQ + Celery。上述功能已按模块实现并完成本地回归；默认仍使用 PostgreSQL 消费和精确向量检索，新模式通过配置启用。详见 [扩展实施清单](python-rag-extensions-checklist.md) 和 [使用指南](../demo/python-rag-extensions.md)。本文以下保留原设计与首版取舍；真实服务、真实模型效果和部署验收尚未完成。

用户目标：简历/面试展示，突出 RAG 与可靠异步诊断的工程闭环。根据用户最新决定，项目统一保留 Python，不引入 Go。截图里的“必写”“二选一”等是参考方案的建议，并非项目现有约束。

## 1. 可行性与取舍

可行，适合基于现有 Python 实现增量演进。现有代码已经覆盖目标技术栈中的多数基础能力。重点是隔离模型慢路径、补齐可追溯 RAG、人工反馈与可比较的评测，继续复用现有解析、检测、关联、控制台和监控。

| 截图技术 | 项目现状 | 本次决策 |
|---|---|---|
| Docker / Compose | 已有 API、Worker、迁移及可选 profiles | 保留，补独立 Python 诊断 Worker 与含 vector 扩展的 PostgreSQL 镜像 |
| PostgreSQL | 已有业务表、Alembic、任务租约、重试、死信、通知 outbox | 保留，仍是唯一默认持久化存储 |
| pgvector / Embedding | 尚无实际向量检索链路 | 新增，先用于 Agent B 的故障诊断 |
| 语言 | 当前为 Python | 全部保留 Python，以独立进程分离日志处理和模型诊断 |
| 轻量规则引擎 | 已有 ParserSpec 解释器、硬规则、EWMA、Robust Z-Score、TTL 去重 | 复用实现与既有语义，保持统计检测和重复事件合并能力 |
| LangChain / LlamaIndex | 已使用 LangGraph 和 langchain-core；模型由自有网关调用 | 选择现有 LangChain 生态，继续 LangGraph；无需再引入 LlamaIndex 或重写调用层 |
| Prompt / JSON 输出 | 已有严格 JSON Schema 与引用校验 | 增加 Prompt 版本及知识引用，不重复搭建 |
| 置信度 / 熔断 / 白名单 | 已有模型熔断、ParserSpec 白名单；Agent B confidence 来自模型 | 增加诊断策略评分和结构化建议白名单，保留模型原始分数供审计 |
| Redis / RabbitMQ / Celery | 默认 PostgreSQL 任务队列；Redpanda 为独立实验 | 首版暂缓；任务多并不意味着必须新增队列 |
| Streamlit / Vue | 已有零构建 Web 运维台及人工反馈 | 保留，只补知识引用和独立诊断状态 |
| OTel / Grafana | 已有完整可选 profile | 扩展跨 Worker Trace、任务积压、检索指标 |

推荐栈：Python / FastAPI / LangGraph / 现有模型网关；现有 SQLAlchemy + asyncpg；PostgreSQL 17 + pgvector；一个经本项目评测选定的 Embedding；Docker Compose；现有 Web；可选 OTel / Grafana。

不把吞吐或 RAG 准确率提升预先写成结论。数据库写入、锁竞争和模型等待都可能成为瓶颈，必须同条件测量。默认先复用现有串行确定性处理；增加并发、批写或多进程必须由压测结果驱动。

## 2. 代码检查发现

- `compose.yaml`、`pyproject.toml`：现有 Python 默认栈已较完整，尚无向量列或 Embedding 依赖。
- `apps/log_worker/.../worker.py`：逐任务处理，在机器人数据库锁内等待整个 EventPipeline。
- `apps/event_worker/.../pipeline.py`：检测、状态落库、窗口关联后直接 `await AgentBService.analyze()`。因此当前 Agent B 实际仍处在日志完成路径，服务注释的“off the hot path”不是运行隔离。
- `apps/control_api/.../repository.py`：已有 `FOR UPDATE SKIP LOCKED`、租约恢复、退避、死信、机器人 advisory lock；不必用 Celery 重新实现这些能力。
- 当前 Detector 状态保存与最终日志/事件提交使用不同事务。重构应把状态更新、事件写入、下游任务创建及任务完成放在同一事务中，防止失败重放导致状态重复推进。
- `apps/agent_a/.../generator.py`：将厂商文档全文送给模型，属于文档抽取，尚不是检索增强。
- `apps/agent_b/.../models.py`：EvidencePack 只有候选事件与标准日志，没有检索出的知识片段。
- `apps/agent_b/.../service.py`：校验事件引用，但直接接受模型 confidence 和自由文本 recommended_actions。
- `docs/experiments/week9-streaming.md`：原报告比较内存回放和流式端到端的不同口径，不可作为本次异步拆分前后的性能对比。
- 当前固定数据集有 100,800 条日志、180 个故障标签，传输扰动为零。验收还需增加重复、乱序、补传和崩溃恢复样例。

本次没有运行服务、真实模型调用或容量压测；以上为源码检查，不代表运行环境已验证。

## 3. 目标架构与职责

```mermaid
flowchart TD
    UI[现有 Web 控制台] --> API[Python FastAPI 控制面]
    SIM[模拟器 / 设备日志] --> API
    API --> J[(PostgreSQL 日志任务)]
    J --> LOG[Python 日志 Worker]
    LOG --> E[(标准日志 / Detector 状态 / CandidateEvent)]
    LOG --> D[(持久化诊断任务)]
    D --> PY[Python 诊断 Worker]
    E --> PY
    PY --> RULE[窗口关联 / 规则初步结论]
    RULE --> I[(Incident / 通知 outbox)]
    PY --> RET[型号与固件过滤 / 错误码匹配 / 向量检索]
    KB[厂商手册 / 排障文档 / 经审核历史案例] --> INDEX[Python 切分与 Embedding]
    INDEX --> V[(同一 PostgreSQL 的知识表与向量)]
    V --> RET
    RET --> AG[LangGraph Agent B / 现有模型网关]
    AG --> CHECK[事件与知识引用校验 / 策略评分 / 建议白名单]
    CHECK --> I
    I --> API
    UI --> FB[人工确认或纠正]
    FB --> API
    API --> KB
```

现有 Python 日志 Worker 负责信封验证、已审批 ParserSpec 解析、数据质量和硬规则、统计 Detector、TTL 重复事件合并，复用既有模块。新增独立 Python 诊断 Worker，负责跨部件窗口关联、证据图、规则根因排序、知识检索和 Agent B 研判。Agent A 的生成、审批和激活继续沿用现有流程。日志 Worker 不调用 LLM，诊断 Worker 不再次推进 Detector 状态。

默认服务为 `postgres`、`migrate`、`api`、现有 `worker` 和新增 `diagnosis-worker`。两个 Worker 使用现有 Python 镜像，通过不同入口命令启动。文档索引由 Python 命令执行初始批处理，增量更新复用数据库索引任务；暂不独立部署 Embedding 服务。监控仍用可选 profile。

每类任务有明确的消费职责：日志任务由日志 Worker 消费，诊断任务由诊断 Worker 消费。重构前的 Golden 与回放结果作为确定性行为基线；两个链路不同时处理同一正式日志任务。模型诊断与规则初步结论更新同一事故时，使用证据版本和状态校验避免覆盖。

日志任务成功表示标准化与候选事件已持久化，诊断有独立 `pending/running/succeeded/fallback/failed` 状态。API、Web、评测和验收脚本必须一起更新，避免把“日志完成”误当作“模型诊断完成”。

## 4. Python 处理链路与异步可靠性

1. 以现有 Pydantic 和导出的 JSON Schema 为契约来源。日志 Worker、诊断 Worker、API 与回放共用模型及解析/检测函数，保留哈希、固件匹配、语义校验及边界规则。
2. 用既有 Golden 和固定回放验证稳定 ID、payload SHA-256、解析状态、规则命中和证据集合，覆盖异步拆分前后行为。公共契约新增字段时明确版本和旧数据兼容策略。
3. 固定 `tenant_id + robot_id` 的锁作用域；沿用数据库 advisory lock，同机器人状态更新串行。多个 Worker 进程仍须遵守同一锁与租约协议。租约竞争不等于保证事件时间顺序，乱序策略必须显式记录。
4. 处理事务内校验任务所有权及认领代次，锁定状态，执行确定性处理，原子保存状态、日志、候选事件、诊断任务和任务完成。租约丢失后的旧消费者不得提交。
5. 按事故窗口合并诊断请求，避免每条重复告警都调用模型。记录证据版本/摘要；模型调用时不持有机器人锁或长数据库事务。
6. 模型响应写回时比较证据版本，拒绝过期结果，并保留新任务。不能覆盖人工关闭、纠正或通知抑制状态。
7. 按至少一次处理设计业务幂等；不要宣称跨进程模型调用严格 exactly-once。模型请求可能因崩溃而重复，费用记录应保留调用身份。
8. 最初保留现有异常与乱序语义，新增可复现乱序验收。若引入重排缓冲/允许迟到时间，单独定义行为变化，禁止悄悄改变统计基线和窗口结果。
9. 模型与数据库 I/O 使用现有异步调用；本地 Embedding 推理不得直接阻塞 API 或日志 Worker 的事件循环。首版离线索引，在线查询推理安排在诊断进程的有界执行器，并固定模型副本数；CPU 密集处理是否需要独立进程，由实测决定。

## 5. RAG 的最小业务闭环

优先用于 Agent B：解释未知/组合故障，并为建议提供型号适用的文档依据。Agent A 的小文档全文抽取继续工作，大文档分段检索放到后续。

### 知识与索引

- 来源：现有六份厂商协议，加上明确的故障机理与排障步骤；审核后的历史 Incident 才作为案例。只拿错误码字段做知识库，难以展示 RAG 增益。
- 建议表：`knowledge_documents`、`knowledge_chunks`、`knowledge_index_jobs`、`diagnosis_jobs`。记录来源版本、内容 hash、厂商、硬件、型号、固件区间、原文行号、审核状态、切分版本、Embedding 模型及修订号。
- 切分按标题和完整故障条目，保持错误码、原因、步骤在同片段，并受模型 Token 上限约束。先支持 Markdown/纯文本，PDF/OCR 暂缓。
- 初始候选 `BAAI/bge-small-zh-v1.5`，中文向量维度为 512；固定模型修订，记录归一化和查询指令。中英文混合内容需要另测，不默认它在硬件语料上表现最好。[模型卡](https://huggingface.co/BAAI/bge-small-zh-v1.5)
- 同一索引空间只用同一 Embedding 模型与修订；换模型需重建并切换索引版本，不混用即使维度相同的向量。
- PostgreSQL 保持当前主版本，部署含 pgvector 扩展的固定镜像，Alembic 执行扩展及表迁移。先在数据库副本演练备份恢复与镜像替换，不直接冒险复用旧数据卷。

### 检索与推理

1. 从 CandidateEvent 构造查询，使用错误码、异常指标、厂商/型号和故障摘要；不把全部原始日志转成向量。
2. 查询时强制按租户、来源审核状态及设备适用范围过滤。错误码用结构化精确匹配，描述用向量召回，两路融合排序，保留 Top-k 来源。
3. 中文首版不假设 PostgreSQL 默认全文检索分词效果足够；先用错误码精确检索 + 向量检索，分词与 reranker 由失败样例再驱动。
4. 小知识库先做精确向量搜索；扩容后再考虑 HNSW。近似索引的过滤可能减少返回结果，需单测固件/型号过滤下的召回。[pgvector 官方说明](https://github.com/pgvector/pgvector)
5. EvidencePack 新增带版本的知识片段；输出将观测证据 `event_ids` 与知识依据 `chunk_ids` 分开。历史案例不是当前机器人故障发生的证据。
6. 校验引用 ID、片段版本、适用范围和引用内容；提示词视手册与日志为不可信数据。合法引用只证明可追溯，不证明语义正确，仍须人工标注评测。
7. 无有效知识时允许使用已有事件分析或规则降级，明确展示“未找到适用知识”；Embedding、模型不可用不影响日志接入和规则告警。

### 决策与反馈

- 将模型自报 confidence 与应用决策评分分开。评分依据事件覆盖、知识相关性、版本匹配和冲突情况；阈值在留出集选择。未做校准前不将分数解释为真实概率。
- 将建议变为有限动作代码及受约束参数，映射为页面文案，未知建议进入人工审核。现有系统没有设备动作执行器，本次不新增自动控制机器人。
- 人工纠正生成待审核知识案例，审核后索引，记录来源血缘。错误反馈不得自动污染知识库。
- 评测不能检索正在评测的目标 Incident 或其纠正答案；按时间/文档/故障家族划分训练参考与留出测试，防止答案泄漏。

## 6. 分阶段执行与验收

估算为熟悉现有 Python 项目、单人全职约 13–20 个工作日（3–4 周）。兼职投入需延长日历时间；未知硬件环境、文档整理和模型接入可能影响估算。

| 阶段 | 工作与交付 | 验收门槛 | 工时 |
|---|---|---|---|
| P0 基线与契约 | 记录现有测试、100,800 条回放、真实 PostgreSQL 端到端基线；冻结 ID/解析/去重语义；补传输扰动数据 | 固定数据 hash、配置、环境和指标口径；有可复现基准命令 | 1–2 天 |
| P1 隔离模型慢路径 | 拆出持久化 diagnosis_jobs 和独立 Python 诊断 Worker；原子提交 Detector 状态和日志；规则结论先落库；独立诊断状态 | 模型超时/断网时日志继续完成；重复/乱序/租约丢失/崩溃测试通过；无状态重复推进；旧诊断不覆盖反馈 | 3–4 天 |
| P2 pgvector 与 RAG | 镜像和迁移、知识导入/切分/索引、精确匹配+向量检索、Agent B 知识引用、索引重建命令 | 真 PostgreSQL + vector 集成测试；错误型号/固件知识不进入结果；无知识/索引失败可降级；留出集生成对比报告 | 4–6 天 |
| P3 页面与反馈 | 结构化建议、评分策略、Prompt/来源血缘、诊断状态、知识引用、纠正审核与增量索引；补跨 Worker OTel | 完整走通告警→检索→诊断→查看来源→纠正→审核→再检索；Trace 跨进程可关联 | 2–3 天 |
| P4 对比与演示 | 同条件重构前/后性能报告；规则 / LLM / RAG 消融评测；恢复与降级演示；更新 README 和演示脚本 | 数据、代码版本、模型/Prompt 版本、环境及原始报告可追溯；简历数字有依据 | 3–5 天 |

P1 先通过确定性行为对照和任务恢复验收，再接入 P2 的知识检索。任何阶段的正确性或恢复门槛未通过，都不进入默认部署。批写、提高并发和多进程扩容仅在实测显示瓶颈后纳入具体改动，不单独增加预设的性能重写阶段。

RAG 可设置首轮参考目标 Recall@5 ≥ 90%，但须先构建覆盖未知码、同名不同厂商、固件差异、无答案及恶意文本的留出集，并根据基线确定最终门槛。引用 ID 校验必须拒绝所有注入的非法引用样例。Top-1 增益与延迟没有预设实测结论。

## 7. 实施覆盖范围

| 范围 | 需要同步修改的内容 |
|---|---|
| 契约 | `packages/schemas`、Agent B models、JSON Schema 导出、Schema 版本及兼容性测试；Incident 新字段不能直接破坏旧记录和 API |
| 任务和存储 | `db.py`、`repository.py`、Alembic、租约/认领代次、诊断与索引任务、版本化写回 |
| 消费与处理 | `apps/log_worker`、`apps/event_worker`、新 `apps/diagnosis_worker`；共用现有 ParserInterpreter、DetectorEngine 和 EventCorrelator，拆分确定性处理与模型研判 |
| RAG | 最小 `packages/knowledge`：切分、Embedding、检索、索引；Agent B service/generator；现有 ModelGateway 保留 |
| 界面与验收 | API contracts/routes、Web dashboard、`verify_real_model_e2e.py`、回放统计、测试 fixtures 与 Golden |
| 部署与工程 | 现有 Python Dockerfile、Compose、Makefile、`.env.example`、Python 依赖锁定、CI 契约/异步恢复/真实 PG-vector 集成测试 |
| 可观测性与文档 | Trace 上下文、阶段延迟、队列深度、死信、检索命中与降级原因；Grafana、README、README_TESTING、ADR；实施完成后同步 PROJECT_PLAN |

不建立通用多模型路由、通用向量库抽象或动态插件系统。新模块只服务本项目已确定的诊断与检索流程。

## 8. 评测、回滚与面试材料

性能分开记录：接入确认延迟、日志处理完成延迟、规则事故可见延迟、模型诊断完成延迟。重构前后使用相同 PostgreSQL、并发、数据、总资源限额和模型配置；数据库重置、预热、重复运行，记录吞吐、P95、CPU/RSS、积压和数据库等待。原链路任务成功包含模型等待，新链路不包含，不能直接比较两者的任务成功延迟；应对齐到标准日志持久化、规则事故可见或模型诊断完成等相同里程碑。不要把内存解析速度与 HTTP/PostgreSQL 端到端数字混在一列。

质量分开记录：解析率、字段准确率、去重率、Precision/Recall/F1、检索 Recall@k/MRR、引用适用性、根因 Top-1/Top-3、无答案处理、降级率、Token 与费用。对比三组：确定性规则、事件证据+LLM、事件证据+知识检索+LLM。报告既给总体值，也给 RAG 真正适用的故障子集，保留负向样例。

回滚采用增加表/字段而非立即删除旧表。切换前保存数据库备份和回放基线。P1 拆分上线前，在数据库副本演练暂停认领、处理租约、完成或明确重排未完成诊断任务以及恢复旧链路的步骤，避免旧 Worker 重复推进 Detector 状态。P2 之后优先关闭 RAG，回到 P1 已支持独立诊断任务的版本，保留事件研判/规则结论。新数据库镜像先在副本测试，旧镜像是否能打开含扩展数据的卷不能想当然。

Redpanda/ClickHouse 保留为已有实验 profile。只有压测表明任务表或长期日志分析成为瓶颈时，再决定消息队列/分析存储；选 RabbitMQ 或继续现有 Redpanda 需给出实际需求依据，不同时新增多个。

最终面试材料应包含：一张架构图、日志与诊断进程的职责及事务边界、一个租约恢复或过期结果写回案例、一组公平性能对比、一组 RAG 消融结果、人工反馈闭环，以及能一键运行的 3–5 分钟演示。可以表述“基于 Python 构建机器人日志诊断平台，将确定性日志处理与 LLM 诊断隔离，通过可追溯检索辅助根因分析”；吞吐与准确率数字必须由实际报告补全。

## 9. 官方依据

- [pgvector](https://github.com/pgvector/pgvector)：扩展部署、精确与近似检索、索引过滤限制。
- [BGE-small-zh-v1.5 模型卡](https://huggingface.co/BAAI/bge-small-zh-v1.5)：中文模型维度、推理用法和相似度说明。
- [LangGraph interrupt](https://reference.langchain.com/python/langgraph/types/interrupt)：人工中断依赖 checkpointer，因此已有 Agent A 的持久化审批流程应保留。

边界：本计划针对本地/单用户项目与面试演示，沿用现有部署范围；未证明真实设备容量与诊断准确率。当前工作区 Git 元数据不可用，实施前还需确认可用的版本备份/分支环境。
