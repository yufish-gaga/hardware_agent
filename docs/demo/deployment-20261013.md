# 本机部署记录：2026-10-13

用户授权直接应用现有代码到部署。Docker socket 权限调整后可执行；检查发现本机 default Docker context 没有容器、镜像或数据卷，因此按 `/home/yu/robot_hardware_agent/compose.yaml` 初始化本机部署。这不是对另一台主机旧数据库的升级。

控制台：[http://localhost:8000](http://localhost:8000)。API 与 PostgreSQL 健康；独立日志 Worker、诊断 Worker 运行并写入心跳；一次性 migrate 服务成功退出。PostgreSQL 17 / pgvector 0.8.1，Alembic 版本为 `0005`。

## 当前功能开关

| 配置 | 当前值 |
| --- | --- |
| PDF/OCR | 已安装并开启，`.env` 持久化 `ROBOLOG_ENABLE_OCR=true` |
| OCR 语言 | eng、chi_sim、osd |
| 诊断消费 | PostgreSQL |
| 向量检索模式 | exact |
| RAG / 重排序 | false / false |
| 模型网关 | 未配置，诊断走规则降级 |

保留 `.env` 其他配置。未启用常驻 RabbitMQ/Celery、流式实验或可观测性额外服务。模型配置、RAG 与队列切换仍按 [扩展指南](python-rag-extensions.md) 操作。

## 已完成验证

- 部署镜像 Python 3.12.15 中完整回归：135 passed、无跳过，覆盖率 85.64%；Ruff 格式/规则检查和 mypy（71 个源文件）通过。
- 真实 PostgreSQL 的迁移、事务锁、租约恢复、pgvector 精确与 HNSW 检索/固件过滤；使用专用测试库。
- 临时 RabbitMQ 的持久消息、发布确认与拒绝进入死信；验证后删除临时容器及匿名卷。
- 主机 HTTP 控制台与 `/health/ready` 返回 200。
- HTTP 日志接入→独立日志 Worker→Incident 1.2→独立诊断 Worker 规则降级；重复提交保持同一任务。
- 实际 API 的 PDF 厂商文档及待审核知识导入保留来源页码；镜像中的 Poppler/Tesseract 和英文 OCR 测试通过。
- 部署后数据库自定义格式备份恢复至独立数据库，验证 `0005` 和日志/事故/知识记录后清理。

验证数据带 `deploy-smoke-` 标识，保留供查看。初次 HTTP 验证漏传必填 `correlation_id`，对应失败任务被保留；修正后链路通过。初次集成测试的 schema/部署库隔离与 Celery 匿名测试函数问题已纠正，最终验证使用专用数据库。

## 备份与证据

- 源码备份：`backups/pre-deploy-20261013-source.tar.gz`，不包含 `.env` 凭据。
- 新数据库迁移前快照：`backups/pre-deploy-20261013-postgres.dump`。
- 部署后可恢复快照：`backups/post-deploy-20261013-postgres.dump`；数据库快照文件权限为 0600。
- 原始构建、迁移、启动、完整测试、HTTP smoke 与恢复记录：`evals/reports/deployment-20261013/`。

真实 Embedding/重排序模型效果、中文扫描件 OCR 质量、跨进程故障注入和容量演练尚未验证。本次的 RabbitMQ 通过结果证明发布/DLQ 行为，不代表常驻 Celery 部署已经启用。
