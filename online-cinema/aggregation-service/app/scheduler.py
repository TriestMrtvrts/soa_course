"""Periodic recompute of the last AGG_LOOKBACK_DAYS days (configurable interval)."""
import datetime as dt
import logging

from apscheduler.schedulers.background import BackgroundScheduler

from app import config
from app.pipeline import Pipeline

logger = logging.getLogger("aggregation.scheduler")


class RecomputeScheduler:
    def __init__(self, pipeline: Pipeline) -> None:
        self._pipeline = pipeline
        self._scheduler = BackgroundScheduler(timezone="UTC")

    def _tick(self) -> None:
        today = dt.datetime.now(dt.timezone.utc).date()
        for offset in range(config.AGG_LOOKBACK_DAYS):
            day = today - dt.timedelta(days=offset)
            try:
                self._pipeline.recompute(day)
                if config.EXPORT_ON_SCHEDULE:
                    self._pipeline.export(day)
            except Exception:  # noqa: BLE001 — one bad day must not stop the rest
                logger.exception("scheduled recompute failed", extra={"fields": {"date": day.isoformat()}})

    def start(self) -> None:
        self._scheduler.add_job(self._tick, "interval", seconds=config.AGG_INTERVAL_SECONDS,
                                id="recompute", next_run_time=dt.datetime.now(dt.timezone.utc),
                                max_instances=1, coalesce=True)
        self._scheduler.start()
        logger.info("scheduler started", extra={"fields": {
            "interval_seconds": config.AGG_INTERVAL_SECONDS, "lookback_days": config.AGG_LOOKBACK_DAYS}})

    def shutdown(self) -> None:
        self._scheduler.shutdown(wait=False)
