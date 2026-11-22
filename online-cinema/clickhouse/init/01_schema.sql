-- ClickHouse schema for the movie-events pipeline.
-- Runs once on first start (empty data dir) via /docker-entrypoint-initdb.d.
--
-- Flow:  Kafka topic --(Kafka Engine)--> movie_events_kafka
--                     --(Materialized View)--> movie_events (MergeTree, permanent storage)
--
-- Enum fields are read from the Avro record into String columns; the timestamp
-- (Avro long / timestamp-millis) lands in a DateTime64(3, 'UTC') column.

-- 1) Kafka Engine table: consumes Avro (Confluent wire format) straight from the topic.
CREATE TABLE IF NOT EXISTS cinema.movie_events_kafka
(
    event_id         String,
    user_id          String,
    movie_id         String,
    event_type       String,
    timestamp        DateTime64(3, 'UTC'),
    device_type      String,
    session_id       String,
    progress_seconds Nullable(Int32)
)
ENGINE = Kafka
SETTINGS
    kafka_broker_list            = 'kafka-1:9092,kafka-2:9092',
    kafka_topic_list             = 'movie-events',
    kafka_group_name             = 'clickhouse-movie-events',
    kafka_format                 = 'AvroConfluent',
    format_avro_schema_registry_url = 'http://schema-registry:8081',
    kafka_num_consumers          = 1,
    kafka_max_block_size         = 1048576,
    kafka_skip_broken_messages   = 1;

-- 2) Permanent storage. Partition by month, sort for the daily/analytical queries
--    (filter by date + event_type, group by user_id).
CREATE TABLE IF NOT EXISTS cinema.movie_events
(
    event_id         String,
    user_id          String,
    movie_id         String,
    event_type       LowCardinality(String),
    timestamp        DateTime64(3, 'UTC'),
    event_date       Date MATERIALIZED toDate(timestamp),
    device_type      LowCardinality(String),
    session_id       String,
    progress_seconds Nullable(Int32),
    inserted_at      DateTime DEFAULT now()
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(timestamp)
ORDER BY (event_date, event_type, user_id, timestamp);

-- 3) Pump: every row read from Kafka is written to the MergeTree table.
CREATE MATERIALIZED VIEW IF NOT EXISTS cinema.movie_events_mv
TO cinema.movie_events AS
SELECT event_id, user_id, movie_id, event_type, timestamp, device_type, session_id, progress_seconds
FROM cinema.movie_events_kafka;

-- -----------------------------------------------------------------------------
-- Materialized daily aggregates (filled by the Aggregation Service, read by Grafana).
-- ReplacingMergeTree(computed_at): a re-run for the same key replaces the old row
-- (read with FINAL / the latest computed_at).
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cinema.agg_daily_metrics
(
    event_date   Date,
    metric_name  LowCardinality(String),
    metric_value Float64,
    computed_at  DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(computed_at)
ORDER BY (event_date, metric_name);

CREATE TABLE IF NOT EXISTS cinema.agg_top_movies
(
    event_date  Date,
    movie_id    String,
    views       UInt64,
    rank        UInt32,
    computed_at DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(computed_at)
ORDER BY (event_date, movie_id);

CREATE TABLE IF NOT EXISTS cinema.agg_cohort_retention
(
    cohort_date    Date,
    day_number     UInt8,
    cohort_size    UInt64,
    returned_users UInt64,
    retention_pct  Float64,
    computed_at    DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(computed_at)
ORDER BY (cohort_date, day_number);

CREATE TABLE IF NOT EXISTS cinema.agg_device_distribution
(
    event_date  Date,
    device_type LowCardinality(String),
    events      UInt64,
    computed_at DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(computed_at)
ORDER BY (event_date, device_type);
