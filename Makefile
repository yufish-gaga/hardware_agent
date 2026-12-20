.PHONY: install format lint typecheck test check dataset dataset-week6 eval-replay eval-parser benchmark-pipeline eval-detector eval-agent-b eval-week9 test-security test-faults test-week8 test-week9 test-week10 test-failover eval-all verify-real-model schemas up up-streaming up-observability down logs logs-streaming logs-observability ps

install:
	python -m pip install -c requirements.lock -e '.[dev]'

format:
	python -m ruff format .
	python -m ruff check --fix .

lint:
	python -m ruff format --check .
	python -m ruff check .

typecheck:
	python -m mypy

test:
	PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -p pytest_cov --cov --cov-report=term-missing

check: lint typecheck test

dataset:
	python -m robolog_sentinel_simulator.cli generate \
		--config datasets/configs/week1.json \
		--output datasets/generated

dataset-week6:
	python -m robolog_sentinel_simulator.cli generate \
		--config datasets/configs/week6.json \
		--output datasets/generated/week6

eval-replay: dataset-week6
	PYTHONPATH=packages/evaluation/src:packages/schemas/src:packages/operator_sdk/src:packages/detectors/src:packages/correlation/src \
		python -m robolog_sentinel_evaluation.cli \
		--dataset datasets/generated/week6/raw_logs.jsonl \
		--labels datasets/generated/week6/labels.json \
		--manifest datasets/generated/week6/manifest.json \
		--output evals/reports

eval-parser benchmark-pipeline eval-detector eval-agent-b: eval-replay

test-failover:
	PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest tests/api/test_week5_incidents.py -q

test-security:
	PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest tests/security -q

test-faults:
	PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest tests/faults \
		tests/api/test_week5_incidents.py::test_notification_delivery_failure_is_persisted_and_queryable -q

test-week8:
	PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest tests/api/test_week8_dashboard.py \
		tests/security tests/faults \
		tests/api/test_week5_incidents.py::test_notification_delivery_failure_is_persisted_and_queryable -q

test-week9:
	PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest tests/streaming -q

test-week10:
	PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest tests/observability -q

eval-week9: dataset-week6
	docker compose --profile streaming up --build -d redpanda-init clickhouse stream-worker
	docker compose --profile streaming run --rm \
		--user "$(shell id -u):$(shell id -g)" \
		-v "$(CURDIR):/workspace" stream-worker \
		robolog-stream-eval \
		--dataset /workspace/datasets/generated/week6/raw_logs.jsonl \
		--labels /workspace/datasets/generated/week6/labels.json \
		--manifest /workspace/datasets/generated/week6/manifest.json \
		--output /workspace/evals/reports

eval-all: check eval-replay test-failover

verify-real-model:
	./start.sh --core --no-browser
	PYTHONPATH=packages/schemas/src python scripts/verify_real_model_e2e.py \
		--base-url "$${ROBOLOG_VERIFY_BASE_URL:-http://localhost:8000}" \
		--output evals/reports

.PHONY: verify-real-model-rag

verify-real-model-rag:
	./start.sh --no-browser
	PYTHONPATH=packages/schemas/src python scripts/verify_real_model_e2e.py \
		--base-url "$${ROBOLOG_VERIFY_BASE_URL:-http://localhost:8000}" \
		--rag --output evals/reports

schemas:
	python scripts/export_json_schemas.py

up:
	docker compose up --build

up-streaming:
	docker compose --profile streaming up --build -d

up-observability:
	OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4318 \
		docker compose --profile observability up --build -d

down:
	docker compose down

logs:
	docker compose logs -f api worker diagnosis-worker

logs-streaming:
	docker compose --profile streaming logs -f redpanda clickhouse stream-worker

logs-observability:
	docker compose --profile observability logs -f otel-collector prometheus tempo loki grafana

ps:
	docker compose ps

.PHONY: test-rag test-pg-vector knowledge-index knowledge-rebuild eval-rag

test-rag:
	PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest tests/diagnosis tests/knowledge -q

test-pg-vector:
	@test -n "$${ROBOLOG_PG_TEST_URL}" || (echo "Set ROBOLOG_PG_TEST_URL to a disposable PG-vector database"; exit 1)
	PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest tests/integration/test_pg_vector.py -q

knowledge-index:
	python -m robolog_sentinel_knowledge.cli index

knowledge-rebuild:
	python -m robolog_sentinel_knowledge.cli rebuild --actor operator-demo

eval-rag:
	python scripts/evaluate_rag.py --cases datasets/knowledge/holdout.json --output evals/reports/rag.json

.PHONY: test-extensions up-celery knowledge-hnsw

.PHONY: start start-core status stop

start:
	./start.sh

start-core:
	./start.sh --core

status:
	./start.sh status

stop:
	./start.sh stop

test-extensions:
	PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest tests/extensions -q

knowledge-hnsw:
	python -m robolog_sentinel_knowledge.cli hnsw

up-celery:
	docker compose -f compose.yaml -f compose.celery.yaml --profile celery up --build -d
