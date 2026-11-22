"""Synthetic event generator.

Produces realistic per-session sequences so the pipeline has data to aggregate:
  VIEW_STARTED -> (VIEW_PAUSED -> VIEW_RESUMED)* -> VIEW_FINISHED
with progress_seconds growing between view events, plus occasional LIKED / SEARCHED.
Users are drawn from a fixed pool and reappear across days, so retention cohorts form.
"""
import logging
import random
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

from app import config
from app.producer import EventPublisher

logger = logging.getLogger("producer.generator")

USERS = [f"user-{i:04d}" for i in range(400)]
MOVIES = [f"movie-{i:03d}" for i in range(60)]
DEVICES = ["MOBILE", "DESKTOP", "TV", "TABLET"]


def _event(user, movie, etype, ts, session, device, progress=None) -> dict:
    return {
        "event_id": str(uuid.uuid4()),
        "user_id": user,
        "movie_id": movie,
        "event_type": etype,
        "timestamp": int(ts.timestamp() * 1000),
        "device_type": device,
        "session_id": session,
        "progress_seconds": progress,
    }


def _session_events(start: datetime) -> list[dict]:
    """Build one plausible viewing session starting at `start`."""
    user = random.choice(USERS)
    movie = random.choice(MOVIES)
    device = random.choice(DEVICES)
    session = str(uuid.uuid4())
    events: list[dict] = []
    ts = start

    if random.random() < 0.3:  # a search often precedes a view
        events.append(_event(user, movie, "SEARCHED", ts, session, device))
        ts += timedelta(seconds=random.randint(5, 30))

    duration = random.randint(600, 7200)  # 10 min .. 2 h movie
    progress = 0
    events.append(_event(user, movie, "VIEW_STARTED", ts, session, device, progress))

    for _ in range(random.randint(0, 3)):  # pauses / resumes
        ts += timedelta(seconds=random.randint(30, 300))
        progress = min(duration, progress + random.randint(30, 300))
        events.append(_event(user, movie, "VIEW_PAUSED", ts, session, device, progress))
        ts += timedelta(seconds=random.randint(5, 120))
        events.append(_event(user, movie, "VIEW_RESUMED", ts, session, device, progress))

    if random.random() < 0.65:  # ~65% of started views finish (drives conversion metric)
        ts += timedelta(seconds=random.randint(60, 600))
        events.append(_event(user, movie, "VIEW_FINISHED", ts, session, device, duration))
        if random.random() < 0.4:
            ts += timedelta(seconds=random.randint(1, 20))
            events.append(_event(user, movie, "LIKED", ts, session, device))

    return events


class Generator:
    def __init__(self, publisher: EventPublisher) -> None:
        self._publisher = publisher
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    # -------- one-shot historical seed (gives retention/cohort data immediately) ----
    def backfill(self, days: int, sessions: int) -> int:
        now = datetime.now(timezone.utc)
        published = 0
        for _ in range(sessions):
            day_offset = random.randint(0, max(0, days - 1))
            start = now - timedelta(days=day_offset,
                                    seconds=random.randint(0, 86400))
            for ev in _session_events(start):
                self._publisher.publish(ev)
                published += 1
        logger.info("backfill done", extra={"fields": {
            "days": days, "sessions": sessions, "events": published}})
        return published

    # ----------------------------- continuous background stream --------------------
    def start(self) -> bool:
        if self._thread and self._thread.is_alive():
            return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        logger.info("generator started", extra={"fields": {
            "sessions_per_minute": config.GENERATOR_SESSIONS_PER_MINUTE}})
        return True

    def stop(self) -> bool:
        self._stop.set()
        return True

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._stop.is_set()

    def _run(self) -> None:
        interval = 60.0 / max(1, config.GENERATOR_SESSIONS_PER_MINUTE)
        while not self._stop.is_set():
            try:
                for ev in _session_events(datetime.now(timezone.utc)):
                    self._publisher.publish(ev)
            except Exception:  # noqa: BLE001 — keep the stream alive
                logger.exception("generator session failed")
            self._stop.wait(interval)
