# Python + RAG 运行与验收

先读 [ADR](../adr/0004-python-rag-diagnosis.md) 和 [实施清单](../plans/python-rag-refactor-checklist.md)。当前没有执行真实数据库或模型部署验收。以下在新的测试数据库/卷操作；先备份现有数据库。

## 1. 本地检查与数据

```bash
python -m pip install -c requirements.lock -e '.[dev,rag]'
make check
python -m robolog_sentinel_simulator.cli generate \
  --config datasets/configs/python-rag-disturbed.json --output /tmp/robolog-disturbed
```

扰动数据固定 seed，包含重复、乱序和延迟补传（924 条输入，12 个标签）。生产多 Worker 恢复行为用真实 PostgreSQL 验收，不能用 SQLite 测试替代。

依赖由 `uv.lock` 固定，`requirements.lock` 是包含全部 extras 的约束导出；pip 仍只安装本次选中的 extra。更新依赖时用 `uv lock` 与 `uv export --all-extras --no-hashes --no-emit-project --locked --format requirements-txt --output-file requirements.lock` 同步两个文件。Docker、Makefile 和 CI 都应用该约束。

## 2. 新数据库启动与真实 PG 验收

配置 `.env` 中已有模型网关参数，先保持 `ROBOLOG_RAG_ENABLED=false`。Compose 使用新 pgvector 卷，旧卷不会被覆盖。禁止删除旧卷；迁移旧业务数据应先在副本 `pg_dump/pg_restore` 演练，验证后再切换。

```bash
docker compose up --build -d
# 使用专用测试数据库；集成测试只创建/清理随机 schema，不清空业务表。
ROBOLOG_PG_TEST_URL=postgresql+asyncpg://robolog:robolog@localhost:5432/robolog \
  make test-pg-vector
```

测试包含迁移、真实 vector 列与距离查询、设备过滤、数据库机器人锁、诊断租约重认领和旧代次拒绝。真实多 Worker/崩溃压力、备份恢复和容量验收仍需要实际环境演练。

## 3. 导入、审核和索引

`datasets/knowledge/manifest.json` 引用六份现有协议与六份演示排障文档。内容有来源标记，人工确认适用范围后才能批准。

```bash
# 镜像中安装 RAG extra；不会把本地模型加载到日志 Worker。
ROBOLOG_DIAGNOSIS_EXTRAS=rag docker compose build diagnosis-worker
# 导入后默认待审核。
docker compose run --rm -v "$PWD/datasets:/data:ro" diagnosis-worker \
  robolog-knowledge import /data/knowledge/manifest.json
```

在事故详情的“审核知识案例”查看内容和设备范围，逐条审核；也可使用 `robolog-knowledge review DOCUMENT_ID --actor operator-demo`。拒绝的内容不会检索。审批 API 不自动审批反馈。

```bash
docker compose run --rm diagnosis-worker robolog-knowledge index
# 用相同模型重建；失败保留原活动索引。更换模型必须另建索引版本。
docker compose run --rm diagnosis-worker robolog-knowledge rebuild --actor operator-demo
ROBOLOG_RAG_ENABLED=true ROBOLOG_DIAGNOSIS_EXTRAS=rag \
  docker compose up -d diagnosis-worker
```

`ROBOLOG_RAG_ENABLED` 和 extra 可持久写入 `.env`。首次模型下载可能耗时；下载/索引失败不影响日志接入，失败原因保存在索引任务中。离线索引成功后再开启检索。超出 Token 上限的条目应在源文档增加标题分段，再导入新文档版本。

## 4. 3–5 分钟演示

1. 打开 [本地控制台](http://localhost:8000)，提交模拟故障或执行 `make verify-real-model`。
2. 查看日志任务已成功、规则事故已出现，同时独立诊断任务为 pending/running。
3. 等待模型诊断，查看事件证据、Prompt、模型自评分、未校准策略评分及知识原文行号。
4. 提交有依据的根因纠正，查看知识候选为 pending；审核后等待增量索引。
5. 在另一个事故上检索审核案例；原事故及留出评测目标排除其自身纠正答案。
6. 关闭 RAG 或暂时关闭模型配置，展示日志和规则告警继续工作、诊断明确 fallback。

用 `make test-rag` 展示慢模型和过期结果保护；这些是可复现的测试演示，不替代真实硬件恢复验收。

## 5. 留出与消融报告

```bash
python scripts/evaluate_rag.py --cases datasets/knowledge/holdout.json \
  --output evals/reports/rag-retrieval.json
# 仅结构化错误码召回的消融，不调用 Embedding。
python scripts/evaluate_rag.py --cases datasets/knowledge/holdout.json \
  --exact-only --output evals/reports/rag-exact.json
# 显式调用已配置的真实模型，比较规则、事件+LLM、检索+LLM，并记录用量。
python scripts/evaluate_rag.py --cases datasets/knowledge/holdout.json \
  --ablation --output evals/reports/rag-ablation.json
```

这些命令读取已有的已审核索引，不会把留出答案导入知识库。8 条留出查询只是演示集，包含未知码、厂商差异、无适用固件和恶意字符串；Recall@5/MRR 采用来源与起始行标注。报告保留每个样例、知识 hash、模型和索引版本。不要将它作为真实设备准确率或 90% 门槛已经达标的证明。

## 6. 公平端到端性能

在重构前源码及对应的干净数据库、新源码及新数据库上分别启动服务，固定 PostgreSQL、并发、模型与总资源，预热后重复运行以下同一命令。源数据、顺序和限额保持相同；采集容器 CPU/RSS 和数据库等待作为附加记录。

```bash
python scripts/benchmark_async_milestones.py --base-url http://localhost:8000 \
  --dataset /tmp/robolog-disturbed/raw_logs.jsonl --limit 924 --concurrency 1 \
  --environment-note '填写数据库/资源/模型/源码版本/预热信息' \
  --output evals/reports/async-milestones.json
```

命令通过 HTTP 分别观察接入确认、标准日志可见、规则事故可见、独立诊断完成的 P50/P95/P99，包含轮询误差与查询负载；无事故日志不计规则/模型样本。旧链路的日志成功包含模型等待，因此不得直接与新链路日志成功耗时比较。该脚本没有自动重置数据库、删除数据或推断 CPU/RSS。

## 7. 回退

先停止新任务认领，等待运行租约完成或过期，备份数据库和任务状态。优先设 `ROBOLOG_RAG_ENABLED=false` 并重启诊断服务，保留知识表与队列。若恢复拆分前版本，只在数据库副本中恢复匹配备份并演练任务交接；不要直接 downgrade 丢弃知识或让旧 Worker 重放已推进状态的正式日志。
