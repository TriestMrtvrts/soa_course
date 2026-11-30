"""Consumer Service HTTP surface: health, Prometheus metrics, and read API for state."""
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from app.cassandra_store import CassandraStore
from app.consumer import WarehouseConsumer
from app.logging_setup import configure_logging

configure_logging()
logger = logging.getLogger("consumer.api")
state: dict = {}


@asynccontextmanager
async def lifespan(_: FastAPI):
    store = CassandraStore()
    consumer = WarehouseConsumer(store)
    state["store"] = store
    state["consumer"] = consumer
    consumer.start()
    yield
    consumer.stop()
    store.shutdown()


app = FastAPI(title="Warehouse Consumer Service", version="1.0.0", lifespan=lifespan)


@app.get("/health")
def health():
    """200 if the consumer is connected to Kafka and Cassandra is reachable, else 503."""
    consumer: WarehouseConsumer = state["consumer"]
    store: CassandraStore = state["store"]
    cassandra_ok = False
    try:
        cassandra_ok = store.ping()
    except Exception as exc:  # noqa: BLE001
        logger.warning("cassandra ping failed", extra={"fields": {"error": str(exc)}})
    kafka_ok = consumer.health["running"]
    ok = cassandra_ok and kafka_ok
    return JSONResponse(status_code=200 if ok else 503, content={
        "status": "ok" if ok else "unavailable",
        "kafka": kafka_ok, "cassandra": cassandra_ok})


@app.get("/metrics")
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/dlq")
def dlq(max: int = 20):
    """Peek recent Dead Letter Queue messages (for inspection / e2e checks)."""
    return {"messages": state["consumer"].peek_dlq(max_messages=max)}


@app.get("/inventory/{product_id}")
def inventory_by_product(product_id: str):
    return state["store"].get_inventory_by_product(product_id)


@app.get("/inventory/{product_id}/{zone_id}")
def inventory_cell(product_id: str, zone_id: str):
    return state["store"].get_inventory_cell(product_id, zone_id)


@app.get("/zone/{zone_id}")
def zone(zone_id: str):
    return state["store"].get_zone(zone_id)


@app.get("/orders/{order_id}")
def order(order_id: str):
    result = state["store"].get_order(order_id)
    if result is None:
        return JSONResponse(status_code=404, content={"error_code": "NOT_FOUND", "order_id": order_id})
    return result
