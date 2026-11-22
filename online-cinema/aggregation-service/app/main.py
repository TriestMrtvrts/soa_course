"""Aggregation Service: scheduled + on-demand recompute, metrics API, S3 export."""
import datetime as dt
import logging
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app import config
from app.logging_setup import configure_logging
from app.pipeline import Pipeline
from app.scheduler import RecomputeScheduler

configure_logging()
logger = logging.getLogger("aggregation.api")

state: dict = {}


@asynccontextmanager
async def lifespan(_: FastAPI):
    pipeline = Pipeline()
    scheduler = RecomputeScheduler(pipeline)
    state["pipeline"] = pipeline
    state["scheduler"] = scheduler
    scheduler.start()
    yield
    scheduler.shutdown()


app = FastAPI(title="Aggregation Service", version="1.0.0", lifespan=lifespan)


def error_body(status: int, code: str, message: str, details=None) -> JSONResponse:
    return JSONResponse(status_code=status,
                        content={"error_code": code, "message": message, "details": details})


def _parse_date(value: str) -> dt.date:
    return dt.date.fromisoformat(value)


@app.exception_handler(ValueError)
async def _value_error(_: Request, exc: ValueError):
    return error_body(400, "VALIDATION_ERROR", "Invalid date, expected YYYY-MM-DD", {"reason": str(exc)})


@app.middleware("http")
async def access_log(request: Request, call_next):
    request_id = str(uuid.uuid4())
    started = time.perf_counter()
    response = await call_next(request)
    response.headers["X-Request-Id"] = request_id
    logger.info("request", extra={"fields": {
        "request_id": request_id, "method": request.method, "endpoint": request.url.path,
        "status_code": response.status_code,
        "duration_ms": round((time.perf_counter() - started) * 1000, 2)}})
    return response


@app.get("/health")
def health():
    pipeline: Pipeline = state["pipeline"]
    checks = {}
    for name, fn in [("clickhouse", pipeline.clickhouse.ping),
                     ("postgres", pipeline.postgres.ping),
                     ("s3", pipeline.exporter.ping)]:
        try:
            checks[name] = bool(fn())
        except Exception as exc:  # noqa: BLE001
            checks[name] = False
            logger.warning("healthcheck failed", extra={"fields": {"dep": name, "error": str(exc)}})
    status = "ok" if all(checks.values()) else "degraded"
    return JSONResponse(status_code=200 if status == "ok" else 503,
                        content={"status": status, "dependencies": checks})


@app.post("/recompute/{date}")
def recompute(date: str):
    """Recompute all metrics for one date now (don't wait for the schedule)."""
    return state["pipeline"].recompute(_parse_date(date))


@app.get("/metrics/{date}")
def metrics(date: str):
    """Read the stored aggregates for a date from PostgreSQL."""
    day = _parse_date(date)
    data = state["pipeline"].postgres.read_day(day)
    if not data["metrics"]:
        return error_body(404, "NOT_FOUND", "No metrics computed for this date", {"date": date})
    return data


@app.post("/export/{date}")
def export(date: str):
    """Export a date's aggregates from PostgreSQL to S3 (overwrites if present)."""
    return state["pipeline"].export(_parse_date(date))
