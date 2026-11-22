"""Business-metric computation in ClickHouse.

Reads raw events from cinema.movie_events (uniq / avg / window functions, not plain
count(*)) and materializes the daily aggregates into the agg_* tables. Returns the
computed values so the caller can mirror them into PostgreSQL.
"""
import datetime as dt
import logging

import clickhouse_connect

from app import config

logger = logging.getLogger("aggregation.clickhouse")


class ClickHouseMetrics:
    def __init__(self) -> None:
        self._client = clickhouse_connect.get_client(
            host=config.CLICKHOUSE_HOST, port=config.CLICKHOUSE_PORT,
            username=config.CLICKHOUSE_USER, password=config.CLICKHOUSE_PASSWORD,
            database=config.CLICKHOUSE_DB,
        )

    def ping(self) -> bool:
        return self._client.command("SELECT 1") == 1

    def _scalar(self, sql: str, params: dict):
        rows = self._client.query(sql, parameters=params).result_rows
        return rows[0][0] if rows and rows[0] else None

    def compute(self, day: dt.date) -> dict:
        """Compute every metric for `day`. Returns a plain-python dict."""
        p = {"d": day, "lim": config.TOP_MOVIES_LIMIT}

        processed = int(self._scalar(
            "SELECT count() FROM movie_events WHERE event_date = {d:Date}", p) or 0)

        dau = int(self._scalar(
            "SELECT uniqExact(user_id) FROM movie_events WHERE event_date = {d:Date}", p) or 0)

        avg_watch = self._scalar(
            "SELECT avg(progress_seconds) FROM movie_events "
            "WHERE event_date = {d:Date} AND event_type = 'VIEW_FINISHED' "
            "AND progress_seconds IS NOT NULL", p)
        avg_watch = float(avg_watch) if avg_watch is not None else 0.0

        conversion = self._scalar(
            "SELECT countIf(event_type = 'VIEW_FINISHED') / "
            "nullIf(countIf(event_type = 'VIEW_STARTED'), 0) "
            "FROM movie_events WHERE event_date = {d:Date}", p)
        conversion = float(conversion) if conversion is not None else 0.0

        # Top movies by views, ranked with a window function.
        top = self._client.query(
            "SELECT movie_id, count() AS views, "
            "row_number() OVER (ORDER BY count() DESC) AS rank "
            "FROM movie_events "
            "WHERE event_date = {d:Date} AND event_type = 'VIEW_STARTED' "
            "GROUP BY movie_id ORDER BY views DESC LIMIT {lim:UInt32}", parameters=p).result_rows
        top_movies = [{"movie_id": m, "views": int(v), "rank": int(r)} for m, v, r in top]

        devices = self._client.query(
            "SELECT device_type, count() AS events FROM movie_events "
            "WHERE event_date = {d:Date} GROUP BY device_type", parameters=p).result_rows
        device_distribution = [{"device_type": d, "events": int(e)} for d, e in devices]

        # Cohort retention curve for the cohort whose FIRST activity date is `day`.
        curve_rows = self._client.query(
            "WITH cohort AS ("
            "  SELECT user_id FROM movie_events GROUP BY user_id HAVING min(event_date) = {d:Date}"
            ") "
            "SELECT dateDiff('day', {d:Date}, event_date) AS day_number, uniqExact(user_id) AS returned "
            "FROM movie_events "
            "WHERE user_id IN (SELECT user_id FROM cohort) "
            "AND event_date BETWEEN {d:Date} AND addDays({d:Date}, 7) "
            "GROUP BY day_number ORDER BY day_number", parameters=p).result_rows
        returned_by_day = {int(dn): int(r) for dn, r in curve_rows}
        cohort_size = returned_by_day.get(0, 0)

        cohort = []
        for n in range(8):
            returned = returned_by_day.get(n, 0)
            pct = round(returned / cohort_size * 100, 2) if cohort_size else 0.0
            cohort.append({"day_number": n, "cohort_size": cohort_size,
                           "returned_users": returned, "retention_pct": pct})

        retention_d1 = cohort[1]["retention_pct"]
        retention_d7 = cohort[7]["retention_pct"]

        return {
            "date": day,
            "processed": processed,
            "metrics": {
                "dau": float(dau),
                "avg_watch_time_seconds": round(avg_watch, 2),
                "view_conversion": round(conversion, 4),
                "retention_d1_pct": retention_d1,
                "retention_d7_pct": retention_d7,
            },
            "top_movies": top_movies,
            "device_distribution": device_distribution,
            "cohort_retention": cohort,
        }

    def materialize(self, result: dict, computed_at: dt.datetime) -> None:
        """Write the computed aggregates into the ClickHouse agg_* tables (for Grafana)."""
        day = result["date"]

        self._client.insert(
            "agg_daily_metrics",
            [[day, name, value, computed_at] for name, value in result["metrics"].items()],
            column_names=["event_date", "metric_name", "metric_value", "computed_at"])

        if result["top_movies"]:
            self._client.insert(
                "agg_top_movies",
                [[day, m["movie_id"], m["views"], m["rank"], computed_at] for m in result["top_movies"]],
                column_names=["event_date", "movie_id", "views", "rank", "computed_at"])

        self._client.insert(
            "agg_cohort_retention",
            [[day, c["day_number"], c["cohort_size"], c["returned_users"], c["retention_pct"], computed_at]
             for c in result["cohort_retention"]],
            column_names=["cohort_date", "day_number", "cohort_size", "returned_users",
                          "retention_pct", "computed_at"])

        if result["device_distribution"]:
            self._client.insert(
                "agg_device_distribution",
                [[day, d["device_type"], d["events"], computed_at] for d in result["device_distribution"]],
                column_names=["event_date", "device_type", "events", "computed_at"])
