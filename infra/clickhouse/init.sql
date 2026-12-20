CREATE DATABASE IF NOT EXISTS robolog_stream;

CREATE TABLE IF NOT EXISTS robolog_stream.raw_logs
(
    benchmark_run_id LowCardinality(String),
    raw_log_id String,
    tenant_id LowCardinality(String),
    robot_id String,
    component_id String,
    event_time DateTime64(3, 'UTC'),
    envelope String,
    ingested_at DateTime64(3, 'UTC')
)
ENGINE = ReplacingMergeTree(ingested_at)
PARTITION BY toYYYYMM(event_time)
ORDER BY (benchmark_run_id, raw_log_id);

CREATE TABLE IF NOT EXISTS robolog_stream.canonical_logs
(
    benchmark_run_id LowCardinality(String),
    log_id String,
    raw_log_id String,
    tenant_id LowCardinality(String),
    robot_id String,
    component_id String,
    event_time DateTime64(3, 'UTC'),
    operator_id LowCardinality(String),
    operator_version LowCardinality(String),
    parse_status LowCardinality(String),
    canonical String,
    canonical_hash FixedString(64),
    processing_latency_ms Float64,
    processed_at DateTime64(3, 'UTC')
)
ENGINE = ReplacingMergeTree(processed_at)
PARTITION BY toYYYYMM(event_time)
ORDER BY (benchmark_run_id, raw_log_id);

CREATE TABLE IF NOT EXISTS robolog_stream.candidate_events
(
    benchmark_run_id LowCardinality(String),
    event_id String,
    raw_log_id String,
    tenant_id LowCardinality(String),
    robot_id String,
    event_type LowCardinality(String),
    start_time DateTime64(3, 'UTC'),
    end_time DateTime64(3, 'UTC'),
    candidate String,
    processed_at DateTime64(3, 'UTC')
)
ENGINE = ReplacingMergeTree(processed_at)
PARTITION BY toYYYYMM(start_time)
ORDER BY (benchmark_run_id, event_id);

CREATE TABLE IF NOT EXISTS robolog_stream.processing_errors
(
    benchmark_run_id LowCardinality(String),
    raw_log_id String,
    error_code LowCardinality(String),
    message String,
    failed_at DateTime64(3, 'UTC') DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(failed_at)
ORDER BY (benchmark_run_id, raw_log_id);
