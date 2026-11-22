import os

CLICKHOUSE_HOST = os.getenv("CLICKHOUSE_HOST", "localhost")
CLICKHOUSE_PORT = int(os.getenv("CLICKHOUSE_PORT", "8123"))
CLICKHOUSE_DB = os.getenv("CLICKHOUSE_DB", "cinema")
CLICKHOUSE_USER = os.getenv("CLICKHOUSE_USER", "cinema")
CLICKHOUSE_PASSWORD = os.getenv("CLICKHOUSE_PASSWORD", "cinema")

POSTGRES_DSN = os.getenv("POSTGRES_DSN", "postgresql://analytics:analytics@localhost:5444/analytics")

S3_ENDPOINT_URL = os.getenv("S3_ENDPOINT_URL", "http://localhost:9002")
S3_ACCESS_KEY = os.getenv("S3_ACCESS_KEY", "minioadmin")
S3_SECRET_KEY = os.getenv("S3_SECRET_KEY", "minioadmin")
S3_BUCKET = os.getenv("S3_BUCKET", "movie-analytics")
S3_REGION = os.getenv("S3_REGION", "us-east-1")

# Scheduler: recompute the last AGG_LOOKBACK_DAYS every AGG_INTERVAL_SECONDS.
# The lookback lets retention D1/D7 and cohort curves fill in as later days arrive.
AGG_INTERVAL_SECONDS = int(os.getenv("AGG_INTERVAL_SECONDS", "120"))
AGG_LOOKBACK_DAYS = int(os.getenv("AGG_LOOKBACK_DAYS", "10"))
EXPORT_ON_SCHEDULE = os.getenv("EXPORT_ON_SCHEDULE", "true").lower() == "true"
TOP_MOVIES_LIMIT = int(os.getenv("TOP_MOVIES_LIMIT", "10"))

# Retry for PostgreSQL / S3 writes.
WRITE_MAX_ATTEMPTS = int(os.getenv("WRITE_MAX_ATTEMPTS", "4"))
WRITE_BASE_DELAY_MS = int(os.getenv("WRITE_BASE_DELAY_MS", "200"))
