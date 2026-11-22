"""PostgreSQL store for computed metrics. Writes are idempotent (upsert by date)."""
import datetime as dt
import logging
import time

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app import config

logger = logging.getLogger("aggregation.postgres")


def _with_retry(fn, what: str):
    attempt = 0
    while True:
        attempt += 1
        try:
            return fn()
        except psycopg.Error as exc:
            if attempt >= config.WRITE_MAX_ATTEMPTS:
                logger.error("postgres write gave up", extra={"fields": {"op": what, "attempts": attempt, "error": str(exc)}})
                raise
            delay = (config.WRITE_BASE_DELAY_MS * (2 ** (attempt - 1))) / 1000.0
            logger.warning("postgres write retry", extra={"fields": {"op": what, "attempt": attempt, "sleep_s": round(delay, 3), "error": str(exc)}})
            time.sleep(delay)


class PostgresStore:
    def __init__(self) -> None:
        self._pool = ConnectionPool(config.POSTGRES_DSN, min_size=1, max_size=5,
                                    kwargs={"row_factory": dict_row}, open=True)

    def ping(self) -> bool:
        with self._pool.connection() as conn:
            return conn.execute("SELECT 1 AS ok").fetchone()["ok"] == 1

    def save(self, result: dict, computed_at: dt.datetime) -> None:
        day = result["date"]

        def _write():
            with self._pool.connection() as conn, conn.transaction():
                conn.cursor().executemany(
                    """INSERT INTO daily_metrics (event_date, metric_name, metric_value, computed_at)
                       VALUES (%s, %s, %s, %s)
                       ON CONFLICT (event_date, metric_name)
                       DO UPDATE SET metric_value = EXCLUDED.metric_value, computed_at = EXCLUDED.computed_at""",
                    [(day, name, value, computed_at) for name, value in result["metrics"].items()])

                # top_movies: replace the whole day, then insert the fresh ranking
                conn.execute("DELETE FROM top_movies WHERE event_date = %s", [day])
                if result["top_movies"]:
                    conn.cursor().executemany(
                        """INSERT INTO top_movies (event_date, movie_id, views, rank, computed_at)
                           VALUES (%s, %s, %s, %s, %s)""",
                        [(day, m["movie_id"], m["views"], m["rank"], computed_at) for m in result["top_movies"]])

                conn.cursor().executemany(
                    """INSERT INTO cohort_retention
                           (cohort_date, day_number, cohort_size, returned_users, retention_pct, computed_at)
                       VALUES (%s, %s, %s, %s, %s, %s)
                       ON CONFLICT (cohort_date, day_number)
                       DO UPDATE SET cohort_size = EXCLUDED.cohort_size,
                                     returned_users = EXCLUDED.returned_users,
                                     retention_pct = EXCLUDED.retention_pct,
                                     computed_at = EXCLUDED.computed_at""",
                    [(day, c["day_number"], c["cohort_size"], c["returned_users"], c["retention_pct"], computed_at)
                     for c in result["cohort_retention"]])

        _with_retry(_write, "save")

    def read_day(self, day: dt.date) -> dict:
        """Read everything stored for a day (used by the S3 export)."""
        with self._pool.connection() as conn:
            metrics = conn.execute(
                "SELECT metric_name, metric_value, computed_at FROM daily_metrics WHERE event_date = %s",
                [day]).fetchall()
            top = conn.execute(
                "SELECT movie_id, views, rank FROM top_movies WHERE event_date = %s ORDER BY rank",
                [day]).fetchall()
            cohort = conn.execute(
                "SELECT day_number, cohort_size, returned_users, retention_pct "
                "FROM cohort_retention WHERE cohort_date = %s ORDER BY day_number", [day]).fetchall()
        computed_at = metrics[0]["computed_at"].isoformat() if metrics else None
        return {
            "date": day.isoformat(),
            "computed_at": computed_at,
            "metrics": {m["metric_name"]: m["metric_value"] for m in metrics},
            "top_movies": [{"movie_id": r["movie_id"], "views": r["views"], "rank": r["rank"]} for r in top],
            "cohort_retention": [dict(r) for r in cohort],
        }
