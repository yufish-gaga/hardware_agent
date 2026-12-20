# 暂缓功能扩展实施清单

用户已确认推进原计划暂缓的功能：Agent A 大文档检索、PDF/OCR、检索增强与队列扩展。继续沿用 Python 和已有 PostgreSQL 业务状态，不混用多个新队列。

- [x] E1：Agent A 大文档分段与检索、引用范围校验、修复及审批血缘。
- [x] E2：PDF 文本提取、逐页 OCR、文件/页数/超时限制、来源页码，API/CLI 导入。
- [x] E3：中文词项召回、可选模型重排序、可选 HNSW 和过滤不足时的精确回退。
- [x] E4：RabbitMQ + Celery 可选消费，PostgreSQL 持久派发与租约幂等、失败恢复。
- [x] E5：依赖锁、部署 profile、API/页面、JSON Schema、文档和回归测试同步。

## 本地验证（2026-10-12）

- [x] 完整回归：133 passed、2 skipped，覆盖率 85.20%，保持 85% 门槛。
- [x] Ruff、mypy（71 个源文件）、页面 JavaScript 语法检查。
- [x] 实际 PDF 文本解析与系统 Poppler/Tesseract 英文 OCR；输入限制、来源页码和审核流程。
- [x] 大文档检索和引用范围拒绝；中文词项召回、重排序失败降级。
- [x] 派发失败恢复、重复投递、旧任务隔离、人工反馈保护和重试新版本。
- [x] 基础及 Celery Compose 配置解析；Celery profile 不同时启动原诊断轮询服务。
- [x] 真实 PostgreSQL/HNSW 与 RabbitMQ 发布确认、死信集成验收（2026-10-13）。
- [ ] 真实 Embedding/重排序模型与厂商语料效果评估、中文扫描件 OCR 质量评估。
- [x] 实际部署、迁移到 0005、HTTP 接入/独立 Worker/PDF 导入，以及数据库备份恢复验证（2026-10-13）。
- [ ] 跨进程故障注入和容量演练。

## 部署后验证（2026-10-13）

本机 Docker 在执行前没有容器、镜像或数据卷，因此按当前目录的 Compose 初始化部署，未从另一台主机迁移旧数据。API/PostgreSQL 健康，日志和诊断 Worker 运行；PDF/OCR 已开启。保留原配置：PostgreSQL 消费、精确检索，RAG/重排序关闭，未配置模型。完整回归在部署镜像的 Python 3.12.15 中执行：135 passed、无跳过，覆盖率 85.64%；Ruff 和 mypy 通过。

详情见 [部署记录](../demo/deployment-20261013.md)，原始证据见 `evals/reports/deployment-20261013/`。

使用步骤见 [扩展指南](../demo/python-rag-extensions.md)，本轮原始结果和源码清单见 `evals/reports/python-rag-extensions-20261012/`。

备份：`backups/python-rag-extensions-before.tar.gz`。本轮没有修改现有部署；真实服务验收另行记录，不把配置完成当作运行通过。
