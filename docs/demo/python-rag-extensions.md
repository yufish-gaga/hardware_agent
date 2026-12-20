# 暂缓功能：运行与验收

本轮推进 Agent A 大文档检索、PDF/OCR、中文召回与重排序、RabbitMQ/Celery 扩展。基于之前的 Python + RAG 核心；现有数据库和部署没有被启动或升级。修改前备份为 `backups/python-rag-extensions-before.tar.gz`。

2026-10-13 部署更新：用户授权后已在当前目录启动 Compose，迁移到 0005，开启 PDF/OCR，并完成真实 PG/HNSW、RabbitMQ 和备份恢复验证。执行前本机 Docker 为空，未迁移外部主机上的旧部署；下文保留实现阶段记录，当前运行配置见 [部署记录](deployment-20261013.md)。

## 依赖、迁移与默认行为

```bash
python -m pip install -c requirements.lock -e '.[dev,documents]'
alembic upgrade head
make check
```

`0005` 给厂商文档添加来源信息，给诊断任务添加派发时间/重试时间/错误。只在完成备份的目标测试数据库运行迁移。旧数据默认空来源，不删除原有表或字段。Incident 新输出为 1.2，保留 1.0/1.1 读取；Agent A 报告新增检索范围、文档 hash 和来源信息。

默认使用原 PostgreSQL 诊断消费、精确向量检索，重排序关闭。中文词项召回在启用 RAG 后参与融合。日志 Worker 保持确定性处理，不加载 PDF、Embedding 或重排序模型。

## Agent A 大文档

小文档（≤6000 字符）继续全文抽取。大文档按标题和原始行分段，从设备标识、样例字段与修复错误构造查询，使用词项检索选择最多 16000 字符的正文片段。头部身份片段保留，原文行号不重新编号。

模型看到的片段范围进入持久化报告；引用必须同时出现在原文和本次片段范围。修复时重新检索；审批中断、ParserSpec 自测和单独激活保留。超过 1800 字符的单行明确拒绝，应先给原始文本换行，避免隐藏部分内容却仍共享同一个行号。

## PDF 与 OCR

API 默认镜像安装 PDF extra。文本型 PDF 通过 pypdf 读取；无文本页可调用 Poppler 和 Tesseract，支持 `eng` / `chi_sim+eng`。OCR 使用独立后台线程和逐页子进程，不阻塞 API 事件循环。

```bash
ROBOLOG_ENABLE_OCR=true docker compose build api
ROBOLOG_ENABLE_OCR=true docker compose up -d api
```

在控制台的事故详情/知识审核中选择“导入 PDF 或文本”，填写厂商、型号、部件和固件适用范围。可导入故障知识或厂商协议；知识默认待审核，厂商协议生成解析草稿后仍需审批与激活。

文件限制 10 MiB，PDF 限制 100 页，提取文本限制 200000 字符。拒绝加密 PDF。渲染和 OCR 各有每页 30 秒超时。缺运行依赖返回明确错误，页面不会静默丢弃扫描内容。

记录原始文件 hash、提取版本、页码与行号区间、文本/OCR 方法和 OCR 语言。保存上传的原始 PDF 供复核；数据库保存提取文本和来源，不存原 PDF 二进制。知识切分保持故障标题条目的完整性；普通长章节/PDF 页按原始行拆分，采用保守的 450 字符上限避免中文片段超过 BGE 的 Token 窗口。超长故障条目需调整源文本标题，编码器仍检查真实 Token 上限。

CLI 读取元数据 JSON（字段与 KnowledgeDocument 相同，`content` 和 `source_metadata` 由提取结果填入）：

```bash
robolog-knowledge import-file manual.pdf metadata.json --ocr-language chi_sim+eng
# 文本型 PDF 不使用 OCR
robolog-knowledge import-file manual.pdf metadata.json --no-ocr
# 导入后先人工审核，再索引
robolog-knowledge review DOCUMENT_ID --actor operator-demo
robolog-knowledge index
```

## 中文召回、重排序和 HNSW

错误码精确匹配、中文字符二元词项/协议字段 BM25、精确向量召回通过 RRF 融合。由已知事件类型添加中文故障描述，不嵌入原始日志文本。所有分支先应用租户、审核、设备范围和留出限制。

```bash
# Sentence Transformers 用于 Embedding 和可选 CrossEncoder。
python -m pip install -c requirements.lock -e '.[rag]'
ROBOLOG_RAG_ENABLED=true ROBOLOG_RERANKER_ENABLED=true robolog-diagnosis-worker
# Docker 模式
ROBOLOG_RAG_ENABLED=true ROBOLOG_RERANKER_ENABLED=true \
  ROBOLOG_DIAGNOSIS_EXTRAS=rag docker compose up --build -d diagnosis-worker
```

重排序候选为 `BAAI/bge-reranker-base` 修订 `2cfc18c`，召回 20 个候选后输出 5 个。一个模型副本、一个后台线程；其分数保留为排序分数，不作为故障概率。加载/推理失败保留融合召回结果，未知候选 ID 拒绝。未在真实硬件语料上证明准确率提升。

HNSW 必须先在测试数据库构建索引，再启用：

```bash
make knowledge-hnsw
ROBOLOG_VECTOR_SEARCH=hnsw robolog-diagnosis-worker
python scripts/evaluate_rag.py --cases datasets/knowledge/holdout.json \
  --vector-search hnsw --reranker --output evals/reports/rag-enhanced.json
```

构建使用 PostgreSQL 并发索引，pgvector 采用 `hnsw.iterative_scan=strict_order`。过滤后候选不足时关闭索引扫描执行精确回退，避免把近似检索不足当成无答案。SQLite 不支持 HNSW 索引构建。真实执行计划、过滤召回和延迟仍需实测。

## RabbitMQ + Celery

```bash
# 可选 overlay 会移除默认诊断轮询服务；日志 Worker 继续运行。
make up-celery
# 若需要 RAG，在 .env 配置：ROBOLOG_RAG_ENABLED=true
# 并设置 ROBOLOG_CELERY_EXTRAS=queue,rag
```

服务为原 PostgreSQL/migrate/API/log-worker，加 RabbitMQ、dispatcher、celery-worker。不同时新增 Redis，也不切换到另一种日志状态存储。管理页面默认绑定本机 `15672`，开发账户配置在 `.env.example`。

派发器先在数据库预约派发并提交，然后联系 RabbitMQ；发送确认后记录时间。失败/派发中崩溃会在预约超时后重发。消息只携带诊断 UUID，原始日志和证据仍在数据库。Celery 使用持久消息、发布确认、延迟确认、进程丢失重投、prefetch=1、单进程并发。数据库仍决定是否能认领及写回；重复消息、旧版本消息不会再次推进 Detector。

broker 拒绝的消息进入 `robolog.diagnosis.dead`，业务失败仍保存在诊断任务中。仅有消息确认并不代表模型结果已保存。模型调用可能因崩溃重复，调用身份与费用记录保留，不能承诺 exactly-once。

启用 RAG 时，派发器仅在有待处理索引任务时发布索引信号，由同一个 Celery 进程处理并复用 Embedding。日志处理不依赖 broker。broker 故障期间规则事故继续可见，模型任务积压保存在 PostgreSQL。

控制台可重试当前 failed/fallback 诊断；API 为 `POST /v1/diagnoses/{job_id}/retry`。重试创建新的 UUID 与版本，不重置旧认领代次。已有人工反馈、已关闭、已被新证据替换的事故禁止此重试。

回到 PostgreSQL 消费模式时，先停止 dispatcher 和 Celery 消费并处理在途租约，再用原 Compose 启动诊断 Worker；保留队列和业务数据，禁止直接删除卷来切换模式。

## 验收

```bash
make test-extensions
# Linux OCR 需要实际可运行的 Poppler/Tesseract；本轮使用系统 Poppler 验证。
# 真服务测试必须使用专用测试数据库和 broker，测试拥有独立 schema/队列。
ROBOLOG_PG_TEST_URL=postgresql+asyncpg://... \
  ROBOLOG_RABBIT_TEST_URL=amqp://... python -m pytest tests/integration -q
```

本轮本地覆盖实际 PDF 文本解析、实际英文 OCR、来源与输入上限、Agent A 片段选择/引用拒绝、中文未知码召回、重排序降级、broker 发布失败恢复、重复投递、重试反馈保护。固定向量/模型 fixture 不代表真实语义质量。CI 添加实际 PG/HNSW 与 RabbitMQ 发布/DLQ测试；当前环境没有 Docker 权限，未执行真实 broker 或 HNSW 服务测试。

依据：[pypdf](https://pypdf.readthedocs.io/en/stable/user/extract-text.html)、[Tesseract](https://tesseract-ocr.github.io/tessdoc/Command-Line-Usage.html)、[pgvector](https://github.com/pgvector/pgvector)、[Celery 确认与重投](https://docs.celeryq.dev/en/stable/userguide/tasks.html)、[BGE reranker](https://huggingface.co/BAAI/bge-reranker-base)。
