# RoboLog Sentinel 启动与验证指南

本文档只用于本地测试和验收，不作为生产部署指南。默认从仓库根目录执行命令：

```bash
cd /home/yu/robot_hardware_agent
```

## 1. 前置条件

- Docker Engine
- Docker Compose v2
- `curl`
- `jq`（用于从 JSON 响应中提取 ID）
- `watch`（可选，用于轮询任务状态）
- 一个支持 OpenAI-compatible Chat Completions 和严格 JSON Schema 结构化输出的模型接口

确认 Docker 可用：

```bash
docker --version
docker compose version
```

## 2. 配置模型接口

首次运行时创建本地配置：

```bash
cp .env.example .env
```

编辑 `.env`，至少填写以下三项：

```dotenv
ROBOLOG_MODEL_BASE_URL=https://你的模型服务/v1
ROBOLOG_MODEL_API_KEY=你的API密钥
ROBOLOG_MODEL_NAME=模型ID
```

项目会请求：

```text
${ROBOLOG_MODEL_BASE_URL}/chat/completions
```

所以 `ROBOLOG_MODEL_BASE_URL` 通常需要包含 `/v1`，但不要包含
`/chat/completions`。模型服务必须支持 `response_format.type=json_schema`；否则 Agent A/B
会收到模型接口错误。

下面两项只用于费用统计，不影响模型调用：

```dotenv
ROBOLOG_MODEL_INPUT_COST_PER_MILLION=0
ROBOLOG_MODEL_OUTPUT_COST_PER_MILLION=0
```

不要提交包含真实密钥的 `.env`。如果模型服务运行在宿主机，容器中的 `localhost` 指向容器自身，
应填写容器可以访问的宿主机地址。

## 3. 启动环境

首次启动：

```bash
docker compose up --build -d
```

修改 `.env` 后重新创建 API 和 Worker：

```bash
./start.sh --core --no-browser
```

检查容器状态：

```bash
docker compose ps
```

预期 `migrate` 成功退出，`postgres` 和 `api` 显示为 healthy，`worker` 显示为 running。查看日志：

```bash
docker compose logs -f api worker
```

按 `Ctrl+C` 只会退出日志查看，不会停止容器。

## 4. 基础健康检查

```bash
curl -fsS http://localhost:8000/health/live | jq
curl -fsS http://localhost:8000/health/ready | jq
curl -fsS http://localhost:8000/health/pipeline | jq
```

`/health/ready` 只用于 API/数据库启动；完整链路还要检查 `/health/pipeline`。
必要消费者无心跳或心跳超过 30 秒时，链路端点返回 503；响应同时包含各队列数量和最老等待年龄。
`/health/ready` 就绪响应应包含：

```json
{
  "status": "ok",
  "database": "ready",
  "worker": "running"
}
```

浏览器入口：

- 控制台：<http://localhost:8000/>
- OpenAPI：<http://localhost:8000/docs>

确认三个模型变量已进入容器（不会输出密钥）：

```bash
docker compose exec api sh -c \
  'test -n "$ROBOLOG_MODEL_BASE_URL" && test -n "$ROBOLOG_MODEL_API_KEY" && test -n "$ROBOLOG_MODEL_NAME" && echo "模型配置已加载"'
```

## 5. 验证基础日志链路和 Agent B

下面的 Aurora 电机日志会触发 `motor_stall` 检测，从而调用 Agent B。每次执行使用新的日志 ID，
避免命中幂等去重：

```bash
VERIFY_ID="$(date +%s)"
EVENT_TIME="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
RAW_HASH="$(printf '%s' '{"current_a":18.5,"error_code":"E_STALL","rpm":0,"status":"STALLED","temperature_c":90}' | sha256sum | cut -d' ' -f1)"

INGEST_RESPONSE="$(curl -fsS -X POST http://localhost:8000/v1/logs \
  -H 'Content-Type: application/json' \
  -H "Idempotency-Key: verify-${VERIFY_ID}" \
  -d "{
    \"schema_version\": \"1.0\",
    \"raw_log_id\": \"raw-verify-${VERIFY_ID}\",
    \"tenant_id\": \"tenant_demo\",
    \"robot_id\": \"robot-model-verify\",
    \"component_id\": \"motor-model-verify\",
    \"hardware_type\": \"motor\",
    \"vendor\": \"aurora\",
    \"model\": \"AR-M1\",
    \"firmware\": \"1.2.0\",
    \"event_time\": \"${EVENT_TIME}\",
    \"observed_time\": \"${EVENT_TIME}\",
    \"sequence_no\": 1,
    \"content_type\": \"application/json\",
    \"payload\": {
      \"rpm\": 0,
      \"current_a\": 18.5,
      \"temperature_c\": 90,
      \"status\": \"STALLED\",
      \"error_code\": \"E_STALL\"
    },
    \"correlation_id\": \"corr-verify-${VERIFY_ID}\",
    \"raw_hash\": \"${RAW_HASH}\"
  }")"

echo "$INGEST_RESPONSE" | jq
STATUS_URL="$(echo "$INGEST_RESPONSE" | jq -r '.status_url')"
```

查询任务，直到状态变成 `succeeded` 或 `failed`：

```bash
watch -n 1 "curl -fsS http://localhost:8000${STATUS_URL} | jq"
```

任务成功后查询事故：

```bash
curl -fsS 'http://localhost:8000/v1/incidents?robot_id=robot-model-verify' | jq
```

判定标准：

- `items` 至少包含一个 Incident；
- `root_causes` 引用了真实 CandidateEvent；
- `incident.lineage.model_name` 为配置的模型名，表示 Agent B 模型结果通过证据校验；
- 如果 `model_name` 为 `null`，系统执行了预期的确定性规则降级，应继续查看 Worker 日志定位模型错误。

## 6. 验证 Agent A 文档生成

上传一份测试厂商文档：

```bash
DOCUMENT_RESPONSE="$(curl -fsS -X POST http://localhost:8000/v1/vendor-documents \
  -H 'Content-Type: application/json' \
  -d '{
    "tenant_id": "tenant_demo",
    "filename": "verify-motor.md",
    "content": "# Verify motor telemetry\nPayload format: rpm=1200|status=RUNNING\n- rpm is a numeric motor speed in revolutions per minute.\n- status is a string containing RUNNING or STALLED.",
    "vendor": "verifyvendor",
    "hardware_type": "motor",
    "model": "VM-1",
    "firmware": "1.0.0",
    "content_type": "text/plain",
    "sample_payloads": ["rpm=1200|status=RUNNING"]
  }')"

echo "$DOCUMENT_RESPONSE" | jq
DOCUMENT_ID="$(echo "$DOCUMENT_RESPONSE" | jq -r '.document_id')"
```

调用 Agent A：

```bash
GENERATION_RESPONSE="$(curl -fsS -X POST http://localhost:8000/v1/operators/generate \
  -H 'Content-Type: application/json' \
  -d "{\"document_id\":\"${DOCUMENT_ID}\"}")"

echo "$GENERATION_RESPONSE" | jq
RUN_ID="$(echo "$GENERATION_RESPONSE" | jq -r '.run_id')"
```

判定标准：

- HTTP 请求成功；
- `status` 为 `review_required`；
- `parser_spec` 不为空；
- `validation_errors` 为空；
- `test_report.failed` 为 `0`；
- `evidence` 中的引文来自上传文档。

查询同一次运行：

```bash
curl -fsS "http://localhost:8000/v1/operators/${RUN_ID}/report" | jq
```

测试人工审批：

```bash
curl -fsS -X POST "http://localhost:8000/v1/operators/${RUN_ID}/approve" \
  -H 'Content-Type: application/json' \
  -d '{
    "approved": true,
    "reviewer_id": "local-tester",
    "note": "Local verification only"
  }' | jq
```

审批只会把解析器标记为 `approved`，不会自动激活。需要激活时，先从 Agent A 报告读取
`parser_spec.metadata.parser_id` 和 `parser_spec.metadata.version`，再执行：

```bash
PARSER_ID="$(echo "$GENERATION_RESPONSE" | jq -r '.parser_spec.metadata.parser_id')"
PARSER_VERSION="$(echo "$GENERATION_RESPONSE" | jq -r '.parser_spec.metadata.version')"

curl -fsS -X POST "http://localhost:8000/v1/operators/${PARSER_ID}/activate" \
  -H 'Content-Type: application/json' \
  -d "{\"version\":\"${PARSER_VERSION}\"}" | jq
```

## 7. 检查模型调用统计

```bash
curl -fsS http://localhost:8000/v1/metrics/summary | jq '.model_usage'
```

真实模型调用并成功记录 usage 后，`calls`、`input_tokens` 和 `output_tokens` 应大于零。部分兼容服务
不返回 usage，此时 Token 可能仍为零，但 API/Worker 日志应能证明请求是否成功。

## 8. 一键真实模型验收

完成 `.env` 模型配置后执行：

```bash
make verify-real-model
```

命令要求 Agent A/B 都实际使用模型；Agent B 如果降级到规则会直接失败，而不是把降级结果伪装成
模型成功。报告包含三类故障的 Top-1、降级率、P95、Token 和估算费用。

## 9. 运行代码质量检查

这部分在宿主机运行，需要 Python 3.12+ 和项目开发依赖：

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
```

```bash
make check
```

该命令依次执行格式检查、Ruff、严格 Mypy、全部 pytest 和不低于 85% 的覆盖率门禁。预期结果为
全部通过。

单独运行关键验收：

```bash
make test-week8
make test-week9
make test-week10
```

Week 9/10 的 Docker 实验环境是可选的，不影响默认 API → PostgreSQL → Worker 链路。

## 10. 常见问题

### API 启动失败或 `/v1/operators/generate` 返回 503

模型地址、密钥和模型 ID 必须同时配置；只填写一部分时 API 会直接拒绝启动，三项均为空时 Agent
功能会禁用并返回 503。检查配置后重新创建容器：

```bash
docker compose up --build -d --force-recreate api worker
docker compose logs --tail=200 api worker
```

### 模型接口返回 400

通常表示模型或兼容服务不支持严格 JSON Schema structured output。确认服务支持
`response_format.type=json_schema`，并确认模型 ID 是接口接受的真实 ID。

### Agent B 产生了 Incident，但 `lineage.model_name` 为 `null`

这表示模型不可用、超时、返回格式错误，或引用了 Evidence Pack 之外的事件/组件；系统已按设计
降级到确定性规则。查看：

```bash
docker compose logs --tail=200 worker
```

### 健康检查连接失败

```bash
docker compose ps
docker compose logs --tail=200 postgres api worker
```

同时检查 `ROBOLOG_API_PORT` 是否被其他程序占用。

### Worker 显示 stale 或任务进入 dead_letter

`stale` 表示最近 30 秒没有收到 Worker 心跳。先检查 Worker 日志；临时故障会自动重试，达到上限
后可在控制台“需人工处理”区域点击“重新入队”，也可调用：

```bash
curl -fsS -X POST http://localhost:8000/v1/ingestions/<job_id>/retry | jq
```

## 10. 停止和清理

停止服务并保留数据库：

```bash
docker compose down
```

删除本项目容器和数据库卷，恢复完全干净的测试环境：

```bash
docker compose down -v
```

`down -v` 会永久删除 PostgreSQL 中的测试日志、Incident、Operator 和 Agent 运行相关数据，执行前
请确认不需要保留这些测试结果。

## 验收清单

- [ ] `docker compose ps` 中 API 和 PostgreSQL 健康
- [ ] `/health/ready` 返回 HTTP 200
- [ ] 日志任务最终为 `succeeded`
- [ ] Agent B 生成 Incident，或在模型异常时正确规则降级
- [ ] Agent A 返回 `review_required` 且自测通过
- [ ] 未审批的 Agent A ParserSpec 无法激活
- [ ] 审批后可以显式激活 ParserSpec
- [ ] `/v1/metrics/summary` 可以查询模型调用统计
- [ ] `make check` 全部通过

## Python + RAG 验收

```bash
make test-rag        # 事务回滚、租约代次、重复/乱序、慢模型、反馈、引用与审核
make check          # 格式、lint、类型与覆盖率（保持原 85% 门槛）
make test-pg-vector  # 必须设置专用 ROBOLOG_PG_TEST_URL；没有配置不算验收通过
```

`tests/integration/test_pg_vector.py` 对真实 PostgreSQL 创建和清理自己的随机 schema，验证迁移、512 维向量查询、过滤与租约；CI 配置了独立 PG-vector 服务。本地没有 Docker 权限，本轮未执行该测试。SQLite 的进程内锁不能证明跨进程数据库锁语义。

真实模型脚本现在等待独立诊断终态，不再把日志 succeeded 当作模型完成。详细的知识导入、检索消融、端到端里程碑压测与回退步骤见 [Python + RAG 演示指南](docs/demo/python-rag-demo.md)。

测试 Embedding 和模型 fixture 不代表语义质量。留出集只用于人工审查与演示评测，不自动作为知识导入数据。固定回放原始报告保存在 `evals/reports/python-rag-20261012/`。

暂缓功能测试入口：`make test-extensions`。包含真实 PDF 文本解析与可用原生 OCR、Agent A 大文档范围、中文词项和重排序降级、持久派发失败恢复及反馈保护。`tests/integration/test_rabbitmq.py` 使用独立随机队列验证发布确认与 DLQ，需专用 `ROBOLOG_RABBIT_TEST_URL`；PG 集成增加 HNSW 过滤回退。CI 安装原生 OCR 并配置 RabbitMQ 测试服务。

## 一键启动脚本

```bash
bash -n start.sh
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest tests/scripts/test_start_local.py -q
```

测试覆盖现有 `.env` 保留、首次配置创建、全量/核心服务选择、消费者切换、构建失败保护、
自定义端口、页面就绪后再打开、HTTP/Celery 等待、sudo 配置透传与停止时数据卷保留。
测试使用命令和网络替身，不启动 Docker；真实全量启动应在有 Docker 权限的本机终端执行 `./start.sh`。

## 审查修复与真实模型闭环

```bash
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest tests/review_fixes tests/scripts -q
make verify-real-model       # 三类故障与 Agent A 留出样例；启动核心消费者
make verify-real-model-rag   # 需 .env 模型三项配置 + ROBOLOG_RAG_ENABLED=true
```

两条验收命令都会先启动当前源码；RAG 命令使用 Celery，验证反馈生成待审核知识、显式审核、
索引完成，以及另一事故的真实模型引用。会写入演示日志、算子和知识，以独立运行 ID 区分。
只有实际模型诊断成功、标签正确、留出样例正确解析且知识引用通过服务校验，才报告通过。
失败时写入独立失败报告并退出 1，不把规则降级当作真实模型成功。

新增 `0006` 回填可索引设备范围和检索词项，并创建 PostgreSQL GIN 索引；按 500 行批次回填，
保留原知识向量及活动索引版本。Compose 的迁移服务自动执行 `alembic upgrade head`。
新增 PG 集成场景用两个独立 Repository/数据库会话并发激活，并在 HNSW 已存在时检查 exact 设置；
本轮仍需在真实 PostgreSQL 上执行。详细范围与验证状态见
[修复清单](docs/plans/python-rag-review-fixes-checklist.md)。
