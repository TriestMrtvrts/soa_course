-- PostgreSQL schema: "ready" business metrics, read by dashboards / S3 export.
-- A recompute for the same date UPDATEs values in place (idempotent, no duplicate rows).

-- Generic daily metric store: date + metric name + value + computed_at (as required).
CREATE TABLE IF NOT EXISTS daily_metrics (
    event_date   date             NOT NULL,
    metric_name  text             NOT NULL,
    metric_value double precision NOT NULL,
    computed_at  timestamptz      NOT NULL DEFAULT now(),
    PRIMARY KEY (event_date, metric_name)
);

-- Top movies by number of views, per day.
CREATE TABLE IF NOT EXISTS top_movies (
    event_date  date        NOT NULL,
    movie_id    text        NOT NULL,
    views       bigint      NOT NULL,
    rank        int         NOT NULL,
    computed_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (event_date, movie_id)
);

-- Cohort retention curve: for a cohort (first-activity date), % back on day N.
CREATE TABLE IF NOT EXISTS cohort_retention (
    cohort_date    date             NOT NULL,
    day_number     int              NOT NULL,
    cohort_size    bigint           NOT NULL,
    returned_users bigint           NOT NULL,
    retention_pct  double precision NOT NULL,
    computed_at    timestamptz      NOT NULL DEFAULT now(),
    PRIMARY KEY (cohort_date, day_number)
);

CREATE INDEX IF NOT EXISTS idx_daily_metrics_date ON daily_metrics (event_date);
CREATE INDEX IF NOT EXISTS idx_top_movies_date    ON top_movies (event_date, rank);
