# RoboLog Sentinel

RoboLog Sentinel 是一个面向机器人硬件日志的多厂商分析平台。本仓库当前完成了 Week 1～10：
共享数据契约、可重复设备模拟器、FastAPI/PostgreSQL 数据链路，以及 ParserSpec 白名单解释器、
不可变版本注册表、离线版本对比、人工激活和回滚；Agent A 可从厂商文档生成带字段证据的
ParserSpec，经校验/有限修复后暂停等待人工审批。标准日志会继续经过硬规则、EWMA/Robust
Z-Score、30 秒时间窗口关联和 LangGraph Agent B，最终生成引用真实 CandidateEvent 的 Incident；
模型不可用、超时或返回非法引用时自动降级到确定性规则结论。

Week 6 增加了零构建步骤的 Web 控制台、10 万条固定数据集回放和可复现评测报告。控制台展示
真实任务吞吐、解析率、端到端延迟、事故证据链、算子版本，以及从模型 API 响应落库的 Token
和估算费用；离线报告明确区分内存回放性能与 HTTP/PostgreSQL 端到端指标。

Week 7 把原先只存在于 Schema 的增强能力接入运行链路：CandidateEvent 在 TTL 内按去重键合并，
关联器输出完整窗口证据边并识别状态、数值、时间、来源和版本冲突；高严重度 Incident 写入持久化
页面通知 outbox，人工误报反馈会关闭 Incident 并抑制尚未发送的通知。固定回放会报告候选事件
去重前后数量、减少比例，以及根因 Top-1/Top-3。

Week 8 将零构建控制台升级为面向演示的运维工作台：支持事故等级/状态筛选、标准日志筛选、
暂停自动刷新、可读的根因与候选事件时间线、冲突和决策血缘查看、人工反馈、通知确认及
ParserSpec 详情。页面继续复用正式 API，且所有不可信动态文本只通过 `textContent` 写入 DOM。
同时增加 Prompt Injection 与故障注入验收：恶意厂商文档不能扩展 ParserSpec 白名单或绕过人工
审批，日志内指令不能伪造 Agent B 证据；模型网关重试/超时、数据库写入超时和通知失败均有
可重复测试。测试矩阵和剩余边界见 [`docs/security/week8-failure-injection.md`](docs/security/week8-failure-injection.md)。

Week 9 增加独立的 Redpanda + ClickHouse 实验链路。它由 Compose 的 `streaming` profile 隔离，
不改变默认的 FastAPI → PostgreSQL 任务表 → Worker 稳定主链路。实验 Worker 按
`tenant_id + robot_id` 分区键消费，复用相同 ParserSpec 与 Detector，批量写入 ClickHouse；
`make eval-week9` 使用 Week 6 的同一固定回放集生成简单版/流式版吞吐、P95 和输出一致性报告。
只有记录数、解析数、候选事件数和 CanonicalLog 摘要全部一致，命令才成功。范围和结果解释见
[`docs/experiments/week9-streaming.md`](docs/experiments/week9-streaming.md)。

Week 10 选择 OTel/Grafana 增强：API 与 Worker 统一发送 Trace、Metric、Log，Trace 上下文可跨越
HTTP → PostgreSQL 任务表 → 独立 Worker；可选 Compose profile 会启动 Collector、Prometheus、
Tempo、Loki 和自动配置的 Grafana Dashboard，并提供失败率、P95 延迟及 Collector 可用性告警。
该 profile 不影响默认主链路，范围与验证步骤见
[`docs/observability/week10-otel-grafana.md`](docs/observability/week10-otel-grafana.md)。

当前可靠性增强将默认链路补齐为可恢复任务系统：Worker 使用带租约的任务认领，临时错误按指数退避
重试，达到上限后进入死信；崩溃遗留的 `processing` 任务会在租约过期后重新认领。按机器人获取的
数据库锁和持久化 Detector 状态保证多个 Worker 不会破坏 EWMA/Robust Z-Score 基线。数据库结构由
Alembic 管理，并兼容接管此前由 `create_all` 创建的本地数据卷。

## 环境要求

当前部署目标是个人本地提效和项目验证，默认租户为 `tenant_demo`，没有提供登录、JWT 或跨用户权限
体系。不要把 API 直接暴露到公网；如未来转为团队服务，再单独增加身份认证和租户隔离。

- Docker Engine 与 Docker Compose v2（推荐，运行完整服务）
- Python 3.12+（仅本地开发和测试需要）

### Docker（推荐）

一键启动所有组件并在就绪后打开前端控制台与 Grafana：

```bash
./start.sh
# 或 make start
```

默认包含 PostgreSQL、迁移、API/前端、日志 Worker、RabbitMQ/Celery/派发器、PDF/OCR、
Collector/Prometheus/Tempo/Loki/Grafana，以及 Redpanda/ClickHouse 流式实验。
前端由 API 直接提供，无需 Node/npm。脚本只在 `.env` 不存在时复制模板，保留现有配置和数据卷；
没有 Docker 权限时在交互终端使用 sudo，Linux 上可启动已安装的 Docker 服务。
首次执行需要网络下载镜像和依赖；RAG 和模型仍按 `.env` 设置启用，开启 RAG 后自动补齐镜像依赖。
全部组件的诊断消费使用 Celery；切回主链路时脚本会先停止另一种消费者。
脚本先构建镜像，再切换消费者；构建失败时保留原消费者运行。

```bash
./start.sh --core            # 仅 PostgreSQL/API/日志 Worker/诊断 Worker，停止扩展组件
./start.sh --no-browser      # 服务器或 SSH 会话；图形会话之外也会自动只显示地址
./start.sh --no-build        # 已有正确镜像时跳过构建
./start.sh --timeout 600     # 延长服务就绪等待
./start.sh status            # 查看全部容器
./start.sh logs              # 查看日志
./start.sh stop              # 停止全部组件，保留数据库和知识数据卷
```

默认地址：控制台 `http://localhost:8000`、Grafana `http://localhost:3000`、
RabbitMQ 管理 `http://localhost:15672`；修改端口后脚本显示解析后的实际地址。
启动过程会等待容器、API、Grafana、RabbitMQ 管理页面就绪，检查 Celery 响应和
`/health/pipeline` 的消费者心跳，再打开页面。
这些就绪检查不代替真实模型、知识索引或设备数据的业务验收。

首次启动时复制环境变量模板；未配置模型也可运行，此时 Agent B 使用确定性规则降级：

```bash
cp .env.example .env
docker compose up --build -d
docker compose ps
```

服务就绪后访问 `http://localhost:8000/`。如端口被占用，可在 `.env` 中修改
`ROBOLOG_API_PORT` 或 `ROBOLOG_POSTGRES_PORT`。常用维护命令：

```bash
make logs       # 查看 API 和 Worker 日志
make down       # 停止服务，保留数据库数据
docker compose down -v  # 停止服务并删除本项目数据库数据
```

需要 Agent A 或模型研判时，在 `.env` 中填写 `ROBOLOG_MODEL_BASE_URL`、
`ROBOLOG_MODEL_API_KEY` 和 `ROBOLOG_MODEL_NAME`，然后重新执行
`docker compose up --build -d`。

配置真实模型后可执行一条自动验收命令：

```bash
make verify-real-model
# 启用 ROBOLOG_RAG_ENABLED=true 后，连同反馈知识闭环一起验收
make verify-real-model-rag
```

它会验证 Agent A 的生成、独立样例、审批、激活和留出样例的实际解析结果，并用三类带标签故障
验证 Agent B。RAG 命令还验证人工反馈、知识审核、索引及另一独立事故的真实模型知识引用。
规则降级、错误标签、索引失败或缺少引用均不算通过；成功和失败分别保存在
`evals/reports/real-model-e2e-*.json` 与 `real-model-e2e-failed-*.json`。
报告包含 Top-1、降级率、P95、Token 与费用。

生成算子前，厂商文档须包含至少一个独立设备样例（`sample_payloads`）；控制台支持输入 JSON
数组，文本日志使用字符串数组。审核页面会同时展示模型自测和上传样例的验证结果。
控制台还显示模型/RAG 开关、消费者心跳、诊断/索引积压年龄，以及知识最新索引任务的失败原因。
`/health/ready` 用于 API/数据库启动就绪，`/health/pipeline` 在必要消费者缺失或过期时返回 503。

本轮修复、性能验证与待执行的真实服务验收见
[审查修复清单](docs/plans/python-rag-review-fixes-checklist.md)。数据库新增迁移 `0006`；一键启动
会自动迁移，已有知识向量无需重建。

### Week 9 流式实验（可选）

`docker compose up` 和 `./start.sh --core` 不包含 Redpanda 或 ClickHouse；`./start.sh` 包含这些
扩展组件。要单独启动隔离的实验组件并运行同一数据集对比：

```bash
make up-streaming
make eval-week9
make logs-streaming
```

报告写入 `evals/reports/week9-*/week9-comparison.{md,json}`。停止命令仍为 `make down`；如需连同
实验数据卷一起清理，可显式执行 `docker compose --profile streaming down -v`。

### Week 10 OTel/Grafana（可选）

```bash
make up-observability
make test-week10
```

打开 `http://localhost:3000` 即可查看已预置的 RoboLog Sentinel Dashboard。先向 API 提交几条日志，
约 10 秒后可查询指标、端到端 Trace 和带 Trace ID 的应用日志。默认匿名访问仅面向本机演示，不能
直接用于公网部署。

### 本地 Python 开发

建议使用独立虚拟环境：

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
```

## 快速验证

```bash
make test
make test-week8
make test-week9
make test-week10
make dataset
make eval-replay
```

也可以通过 Shell 环境变量配置一个支持结构化输出的 OpenAI-compatible 模型：

```bash
export ROBOLOG_MODEL_BASE_URL=https://your-endpoint.example/v1
export ROBOLOG_MODEL_API_KEY=your-key
export ROBOLOG_MODEL_NAME=your-model
docker compose up --build
```

服务就绪后可访问 `http://localhost:8000/` 查看控制台，或访问 `http://localhost:8000/docs`
使用 OpenAPI。`POST /v1/logs` 返回 `202` 和任务查询地址；
Worker 完成处理后，可通过 `GET /v1/ingestions/{job_id}` 查询成功状态或结构化失败原因，并通过
`GET /v1/canonical-logs` 查询解析结果及实际使用的算子版本。事故可通过 `GET /v1/incidents`
查询；`GET /v1/incidents/{id}/evidence` 返回 CandidateEvent 与 CanonicalLog 证据链，
`POST /v1/incidents/{id}/feedback` 记录人工结论。`GET /v1/notifications?status=pending` 提供页面或
上层 SaaS 可消费的通知 outbox；消费方通过
`POST /v1/incidents/{id}/notifications/{channel}` 回写 `sent` 或 `failed`。
失败和死信任务可通过 `GET /v1/ingestions?status=dead_letter` 查询，再调用
`POST /v1/ingestions/{job_id}/retry` 手工重放。单用户控制台也提供相同按钮。

`GET /v1/metrics/summary` 返回控制台使用的实时指标。若配置模型，可同时配置每百万 Token 的
价格，费用会与调用量一起持久化；未配置费率时页面会明确显示“未配置费率”，不会把 0 伪装成
真实价格：

```bash
export ROBOLOG_MODEL_INPUT_COST_PER_MILLION=1.25
export ROBOLOG_MODEL_OUTPUT_COST_PER_MILLION=10.00
```

启动时会幂等注册并激活 Aurora（JSON）与 Nebula（管道分隔文本）的内置 ParserSpec；两套规格
均覆盖 motor、IMU、camera。可通过 `/v1/operators` 注册不可变新版本、运行固定日志对比，
再人工激活或回滚。匹配范围重叠的不同解析器不能同时激活。

Agent A 的演示流程是：向 `POST /v1/vendor-documents` 提交 Markdown/纯文本及设备身份，随后向
`POST /v1/operators/generate` 提交返回的 `document_id`。生成结果会停在 `review_required`；通过
`GET /v1/operators/{run_id}/report` 查看证据和自测，通过
`POST /v1/operators/{run_id}/approve` 恢复工作流。审批只把草案标记为 `approved`，仍须单独调用
激活接口，因此 Agent 没有直接发布权限。

生成的数据位于 `datasets/generated/`：

- `raw_logs.jsonl`：全部通过 `RawLogEnvelope` 校验的原始日志；
- `labels.json`：场景起止时间、根因、期望严重度及关联日志 ID；
- `manifest.json`：数据集版本、随机种子、生成配置和数量统计。

模拟器支持 `normal`、`motor_stall`、`motor_overheat`、`imu_drift`、`imu_impact`、
`camera_frame_drop`、`cross_component_failure` 七种场景，并可独立开启突发、乱序、重复和
断网补传传输行为。完整设计以 [PROJECT_PLAN.md](PROJECT_PLAN.md) 为唯一事实源。

## 目录

```text
apps/simulator/              可配置设备与故障模拟器
apps/control_api/            FastAPI 接入、状态与日志查询
apps/agent_a/                LangGraph 文档抽取、校验修复与人工审批
apps/agent_b/                LangGraph Evidence Pack 研判、引用校验与规则降级
apps/log_worker/             PostgreSQL 任务消费者与 Schema 校验
apps/stream_worker/          可选 Redpanda 消费与 ClickHouse 批量写实验
apps/event_worker/           检测、窗口关联与 Incident 编排
packages/schemas/            Pydantic 模型、错误码和消息契约
packages/operator_sdk/       ParserSpec 白名单解释器、内置规格和离线对比
packages/detectors/          数据质量、硬规则、EWMA 与 Robust Z-Score
packages/correlation/        时间窗口、证据边和根因候选排序
datasets/                    虚拟厂商文档、配置、Golden 数据与标签
docs/adr/                    关键架构决策
docs/experiments/            可选架构实验及结果解释
tests/                       Schema 契约、Golden 和模拟器测试
```

Week 5 的验收由 `tests/api/test_week5_incidents.py` 覆盖：跨部件故障只形成一个 Incident，
所有根因引用均属于真实 Evidence Pack，且非法模型引用会触发规则降级。

## Week 6～7 固定回放与报告

`make eval-replay` 会用固定随机种子生成 100,800 条日志（2 家厂商、3 类硬件、30 个正常窗口、
180 个故障窗口），复用正式 ParserSpec、Detector 和 Correlator 完成回放，并把带数据集哈希、
运行环境和时间戳的报告写入 `evals/reports/<run-id>/`：

- `eval-summary.md/json`：吞吐、P95、解析率、字段准确率、Precision/Recall/F1 和模型成本汇总；
- `parser_eval.json`、`detector_eval.json`、`correlation_eval.json`：分阶段指标、失败样例，以及
  TTL 去重前后候选事件数、减少比例和跨部件合并率；
- `pipeline_benchmark.json`：确定性非 LLM 内存回放性能；
- `agent_b_eval.json`：规则降级 Evidence Pack 的 Schema、证据引用和根因 Top-1/Top-3。

完整质量门禁与回放使用 `make eval-all`。3 分钟演示步骤见
[`docs/demo/week6-demo.md`](docs/demo/week6-demo.md)。

## Python + RAG 重构（2026-10-12）

日志 Worker 已移除模型调用，以一个事务保存 Detector 状态、标准日志、候选事件、规则事故和诊断任务。新增独立 `diagnosis-worker`，按版本校验模型结果，保护人工反馈；日志成功与诊断成功是两个独立里程碑。

新增知识审核、固定 BGE 候选模型、错误码与 pgvector 融合检索、可追溯知识引用、结构化建议和反馈案例。RAG 默认关闭，真实 Embedding/模型效果与 PG-vector 集成尚未在此环境验证。Compose 使用新的 pgvector 数据卷；旧卷保留，升级旧业务数据需先演练恢复。

- [模块清单与验收状态](docs/plans/python-rag-refactor-checklist.md)
- [实现决策与边界](docs/adr/0004-python-rag-diagnosis.md)
- [运行、评测、演示与回退](docs/demo/python-rag-demo.md)
- [100,800 条固定回放对照](evals/reports/python-rag-20261012/comparison.json)

本轮固定回放的解析、检测、关联与规则诊断结果一致；内存回放不代表端到端性能提升。真实 PG 测试入口为 `make test-pg-vector`，小留出集与三组消融入口见演示指南。

### 原计划暂缓功能扩展

Agent A 现在支持大文档分段检索与引用范围校验；文档导入支持 PDF 文本/扫描页 OCR 和页码来源。检索新增中文词项召回、可选 BGE CrossEncoder 和 HNSW；队列可通过独立 overlay 选择 RabbitMQ + Celery，PostgreSQL 保留业务状态和租约。

默认消费与精确检索保持可用，增强模型与新队列按配置启用。见 [扩展指南](docs/demo/python-rag-extensions.md) 与 [扩展清单](docs/plans/python-rag-extensions-checklist.md)。
