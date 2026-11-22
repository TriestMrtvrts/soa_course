"""Ties together: compute in ClickHouse -> materialize in ClickHouse -> upsert in PostgreSQL."""
import datetime as dt
import logging
import time

from app.clickhouse_metrics import ClickHouseMetrics
from app.exporter import S3Exporter
from app.postgres_store import PostgresStore

logger = logging.getLogger("aggregation.pipeline")


class Pipeline:
    def __init__(self) -> None:
        self.clickhouse = ClickHouseMetrics()
        self.postgres = PostgresStore()
        self.exporter = S3Exporter(self.postgres)

    def recompute(self, day: dt.date) -> dict:
        started = time.perf_counter()
        computed_at = dt.datetime.now(dt.timezone.utc)
        logger.info("recompute started", extra={"fields": {"date": day.isoformat()}})

        result = self.clickhouse.compute(day)
        self.clickhouse.materialize(result, computed_at)
        self.postgres.save(result, computed_at)

        took_ms = round((time.perf_counter() - started) * 1000, 1)
        logger.info("recompute finished", extra={"fields": {
            "date": day.isoformat(), "rows_processed": result["processed"],
            "duration_ms": took_ms, **result["metrics"]}})
        return {"date": day.isoformat(), "rows_processed": result["processed"],
                "duration_ms": took_ms, "metrics": result["metrics"],
                "top_movies": result["top_movies"]}

    def export(self, day: dt.date) -> dict:
        return self.exporter.export(day)
