"""Producer Service: HTTP ingest API + synthetic event generator."""
import logging
import time
import uuid
from contextlib import asynccontextmanager

from confluent_kafka.schema_registry.error import SchemaRegistryError
from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app import config
from app.generator import Generator
from app.logging_setup import configure_logging
from app.producer import EventPublisher, PublishError
from app.schemas import MovieEventIn

configure_logging()
logger = logging.getLogger("producer.api")

state: dict = {}


@asynccontextmanager
async def lifespan(_: FastAPI):
    publisher = EventPublisher()
    generator = Generator(publisher)
    state["publisher"] = publisher
    state["generator"] = generator
    if config.GENERATOR_ENABLED:
        generator.start()
    yield
    publisher.close()


app = FastAPI(title="Movie Producer Service", version="1.0.0", lifespan=lifespan)


def error_body(status: int, code: str, message: str, details=None) -> JSONResponse:
    return JSONResponse(status_code=status,
                        content={"error_code": code, "message": message, "details": details})


@app.exception_handler(RequestValidationError)
async def _validation(_: Request, exc: RequestValidationError):
    errors = [{"field": ".".join(map(str, e["loc"])), "message": e["msg"]} for e in exc.errors()]
    return error_body(422, "VALIDATION_ERROR", "Event validation failed", {"errors": errors})


@app.exception_handler(PublishError)
async def _publish_error(_: Request, exc: PublishError):
    return error_body(503, "PUBLISH_FAILED", "Could not publish event to Kafka", {"reason": str(exc)})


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
    gen: Generator = state["generator"]
    return {"status": "ok", "generator_running": gen.running}


@app.post("/events", status_code=202)
def ingest(event: MovieEventIn):
    """Validate an event and publish it to Kafka. Returns its event_id."""
    publisher: EventPublisher = state["publisher"]
    try:
        event_id = publisher.publish(event.to_avro())
    except SchemaRegistryError as exc:
        return error_body(422, "SCHEMA_ERROR", "Event does not match the registered schema",
                          {"reason": str(exc)})
    return {"event_id": event_id, "topic": config.KAFKA_TOPIC}


@app.post("/generate/backfill")
def backfill(days: int = Query(10, ge=1, le=90), sessions: int = Query(500, ge=1, le=20000)):
    """Seed historical sessions spread over the last `days` days (for retention/cohorts)."""
    generator: Generator = state["generator"]
    published = generator.backfill(days, sessions)
    return {"status": "ok", "days": days, "sessions": sessions, "events_published": published}


@app.post("/generate/start")
def gen_start():
    return {"started": state["generator"].start(), "running": state["generator"].running}


@app.post("/generate/stop")
def gen_stop():
    state["generator"].stop()
    return {"stopped": True}
