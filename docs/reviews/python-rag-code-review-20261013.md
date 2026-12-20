# Python/RAG 逻辑链路审查（2026-10-13）

基础规则链路在测试中可以跑通；存在会破坏算子切换和 RAG 边界的缺陷，不宜把“常规测试通过”视为完整闭环验收。本次只审查、隔离复现和记录，未修改业务代码、配置或运行中的数据，也未生成 tar 包。

后续已按用户要求直接修改本地源码；本文件保留审查时的发现和证据，当前修复与未完成验收状态见
[审查修复清单](../plans/python-rag-review-fixes-checklist.md)。

## 验证范围与结论

| 链路 | 证据 | 结论 |
| --- | --- | --- |
| 接入、解析、检测、窗口关联、持久化、规则诊断 | 本次本地 117 项基础测试通过 | 常规流程与既有事务/租约/反馈保护可以跑通 |
| Agent A 生成、修复、审批、激活 | 基础测试与本次伪模型复现 | 编排可跑通，但设备身份/独立输入样例门禁不足 |
| 文档审核、索引、检索、知识引用、反馈案例 | 基础测试使用固定向量/伪模型 | 契约流程可跑通，发现浮点及检索模式缺陷；不证明真实模型效果 |
| PDF/OCR、真实 PostgreSQL/HNSW、RabbitMQ | 此前部署记录：135 passed，覆盖率 85.64% | 属于此前已验证结果，本次没有重跑这些服务测试 |
| 当前部署运行态 | 本次主机访问 localhost:8000 被拒绝，Docker socket 沙箱外仍无权限 | 无法确认当前容器状态；不能沿用此前健康结果声称现在运行正常 |
| 真实 LLM/RAG/Celery 完整业务闭环 | 此前部署 RAG/重排序关闭、模型未配置；RabbitMQ 只验证发布与 DLQ | 尚不能判定已在真实模型与常驻消费者下跑通 |

本次隔离复现使用临时 SQLite 数据库和 InMemorySaver，不涉及部署数据。原始测试与复现证据见 `evals/reports/code-review-20261013/`。

## 需要修复的问题

### R1 [P1] 回滚未检查与其他 active 算子的重叠

位置：[repository.py](/home/yu/robot_hardware_agent/apps/control_api/src/robolog_sentinel_control_api/repository.py:1694)。

可复现：A/v1 匹配 AR-M1；升级 A/v2 改为 AR-M2；随后激活 B/v1 匹配 AR-M1，均合法。此时回滚 A 直接将 A/v1 置为 active，形成两个匹配 AR-M1 的 active 算子。`resolve_active_operator` 抛出 `multiple active ParserSpecs match the device identity`，该型号后续日志处理失败。

修复：回滚与激活共用冲突校验；冲突时事务整体拒绝，保持现有 active 版本。补上述顺序操作的回归测试。

### R2 [P1] 预发行固件版本的重叠判断错误

位置：[repository.py](/home/yu/robot_hardware_agent/apps/control_api/src/robolog_sentinel_control_api/repository.py:107)。

`_semver_key` 丢弃预发行标识，但实际 matcher 使用完整的固件版本顺序。两个不同算子都使用 `[1.2.0-rc.1, 1.2.0)` 时，激活检查将 min/max 都当作 `(1,2,0)`，误判为不重叠，允许同时激活。实际 `1.2.0-rc.2` 日志匹配两者并失败，已在隔离数据库复现。

修复：复用解释器的 `firmware_version_key`，避免在激活和运行时采用不同的版本比较；补预发行区间测试。

### R3 [P2] 浮点相似度越界会让规则降级也失败

位置：[knowledge/repository.py](/home/yu/robot_hardware_agent/packages/knowledge/src/robolog_sentinel_knowledge/repository.py:342)、[knowledge/repository.py](/home/yu/robot_hardware_agent/packages/knowledge/src/robolog_sentinel_knowledge/repository.py:364)。

相似度只限制下界，`model_copy(update=...)` 又跳过字段校验。对正常归一化的 512 维向量，点积可因浮点误差得到 `1.0000000000000002`。本次实际导入、审核、索引、检索后取得该数值；将证据交给 `AgentBService` 时，EvidencePack 重新校验拒绝 `relevance > 1`。即便模型未配置，fallback 节点也校验同一证据并失败，任务只能进入错误重试而非正常规则降级。

修复：两种数据库分支都将相似度限制在 `[0,1]`；补真实非轴向向量的数值边界测试。输入已通过规范化，不应把正常舍入误差当成非法知识。

### R4 [P2] exact 配置不能保证停用 HNSW

位置：[knowledge/repository.py](/home/yu/robot_hardware_agent/packages/knowledge/src/robolog_sentinel_knowledge/repository.py:315)。

exact 与 hnsw 运行同一 `ORDER BY embedding <=> ... LIMIT ...` 查询；exact 分支不限制索引扫描。构建过 HNSW 后，PostgreSQL 仍可能选择近似索引。exact 分支既没有 iterative scan 设置，也没有结果不足的精确回退，切回 exact 并不保证恢复精确召回。

这是源码及官方行为审查结论，本次没有运行真实 PostgreSQL EXPLAIN。[pgvector 官方文档](https://github.com/pgvector/pgvector#monitoring) 使用 `SET LOCAL enable_indexscan = off` 比较精确结果；[过滤说明](https://github.com/pgvector/pgvector#filtering) 说明近似索引扫描后才应用过滤，可能减少返回数。

修复：exact 分支在事务内显式采用精确计划；在已经存在 HNSW 索引、足够规模且设备过滤稀疏的数据上检查执行计划与召回。目前集成测试只有一条候选，不能检出此缺陷。

### R5 [P2] Agent A 只检验模型自己生成的自测

位置：[agent_a/service.py](/home/yu/robot_hardware_agent/apps/agent_a/src/robolog_sentinel_agent_a/service.py:160)。

验证器检查 Schema、引文和 `spec.test_cases`，不核对 matcher 与上传文档的设备身份，也不独立解析 `document.sample_payloads`。已复现：上传 aurora 文档及 `{"rpm":1200}`，模型生成 other_vendor 的 matcher、从 `$.speed` 提取 rpm，并用 `{"speed":1200}` 自测，仍得到 `review_required`、自测失败数 0；用户原样例实际报 `REQUIRED_FIELD_MISSING`。

人工审批仍然存在，不能称为自动绕过审批；问题是系统给了不完整的质量报告，批准后可能出现算子不匹配或真实输入解析失败。

修复：先核对设备身份/固件/内容类型，再用用户提供的样例执行独立解析。失败进入现有修复循环，向审核人展示两种测试结果。

### R6 [P2] 消费者停止时健康端点仍报告成功

位置：[routes.py](/home/yu/robot_hardware_agent/apps/control_api/src/robolog_sentinel_control_api/routes.py:193)。

已复现：数据库正常，但没有日志 Worker 或诊断 Worker 心跳时，`/health/ready` 返回 HTTP 200、`status=ok`、`worker=stale`、`diagnosis_worker=external`。诊断字段保持默认值，没有实际检查，因此监控可能显示健康，而模型任务已停止消费。

注意 Compose 中日志 Worker 的启动依赖 API ready，直接要求 API ready 必须先有日志 Worker 会形成启动环。修复应保留 API/数据库 readiness 的启动语义，另外提供带各消费者心跳/积压年龄的链路健康检查，并配置告警。

### R7 [P1，静态审查] 并发激活未串行化兼容性检查

位置：[repository.py](/home/yu/robot_hardware_agent/apps/control_api/src/robolog_sentinel_control_api/repository.py:1634)。

激活只锁当前版本的行，检查其他 active 算子使用普通 SELECT。两个重叠草稿各自锁不同的行，都可能在对方提交前看到“没有冲突”，然后同时成为 active；表上也没有对应的 active 约束。同一 parser 的两个新版本在还没有 active 版本时也有类似窗口。本次没有真实 PostgreSQL 并发复现，结论来自事务交错及约束检查，不与已复现项混列为实测。

修复：对同一租户的算子状态切换使用一致的事务锁，激活和回滚遵循同一顺序，再执行匹配冲突检查。用两个真实连接和同步屏障验证只有一个激活提交。

## 在正确性修复之后提升

1. **降低检索全量读取成本。** [knowledge/repository.py](/home/yu/robot_hardware_agent/packages/knowledge/src/robolog_sentinel_knowledge/repository.py:254) 每次读入租户所有已审核文档的全文 JSON，再读所有适用片段，Python 现场计算 BM25。即使开启 HNSW，前面的扫描与内存成本依然存在。先测延迟/峰值内存，再把设备范围过滤下推到可索引元数据，限制返回字段，并按活动索引修订缓存词项；撤审/重建必须失效缓存。
2. **去除事故列表的 N+1 查询。** [repository.py](/home/yu/robot_hardware_agent/apps/control_api/src/robolog_sentinel_control_api/repository.py:1279) 为每条事故另查一次当前诊断任务。列表 50 条通常对应 1+50 次查询。批量查询当前 evidence_version 对应任务，保留人工反馈和通知的原语义。
3. **让控制台展示能力和索引状态。** 展示模型是否配置、RAG 是否开启、索引任务 pending/running/failed 及失败原因，避免将“审核通过”误认为“已能检索”。诊断排队年龄比包含所有历史终态的总行数更能说明系统是否堵塞。
4. **补齐实际模型闭环。** 在上述问题修复后，用真实模型验证文档→草稿审批→激活→日志→RAG 诊断→人工纠正→知识审核→索引→另一独立事故再次检索。记录模型、语料、引用正确性和降级原因；已有固定向量测试与 RabbitMQ 发布/DLQ测试不能替代这一步。
5. **补运行恢复检查。** 当前 Compose 的 API/PostgreSQL 未配置自动重启，而 Worker 配置了 `unless-stopped`。明确是否要求 Docker/主机重启后自动恢复，并验证启动依赖和失败恢复；本次端口拒绝连接的根因因 Docker 权限不足尚未确定。

建议顺序：算子状态不变量（R1/R2/R7）→相似度边界与检索模式（R3/R4）→Agent A 独立验证（R5）→链路健康（R6）→真实模型闭环→实测后的性能优化。
