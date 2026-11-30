"""WMS Producer Service: accepts warehouse events over HTTP and publishes them to Kafka."""
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app import config
from app.logging_setup import configure_logging
from app.producer import EventPublisher, PublishError
from app.schemas import WarehouseEventIn

configure_logging()
logger = logging.getLogger("wms.api")
state: dict = {}


@asynccontextmanager
async def lifespan(_: FastAPI):
    state["publisher"] = EventPublisher()
    yield
    state["publisher"].close()


app = FastAPI(title="WMS Producer Service", version="1.0.0", lifespan=lifespan)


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


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/events", status_code=202)
def ingest(event: WarehouseEventIn):
    """Publish one warehouse event. supplier_id present -> serialized with schema v2."""
    publisher: EventPublisher = state["publisher"]
    event_id = publisher.publish(event.to_avro(), event.use_v2)
    return {"event_id": event_id, "schema_version": 2 if event.use_v2 else 1, "topic": config.KAFKA_TOPIC}
