"""Kafka consume loop: at-least-once (manual commit after Cassandra write), idempotent,
out-of-order safe, with a Dead Letter Queue for events that cannot be processed."""
import json
import logging
import threading
import time
from datetime import datetime, timezone

from confluent_kafka import Consumer, Producer, TopicPartition
from confluent_kafka.schema_registry import SchemaRegistryClient
from confluent_kafka.schema_registry.avro import AvroDeserializer
from confluent_kafka.serialization import MessageField, SerializationContext

from app import config
from app.cassandra_store import CassandraStore
from app.metrics import (consumer_lag, event_processing_duration_seconds, events_dlq_total,
                         events_processed_total)
from app.processing import ValidationError

logger = logging.getLogger("consumer.loop")


class WarehouseConsumer:
    def __init__(self, store: CassandraStore) -> None:
        self._store = store
        sr = SchemaRegistryClient({"url": config.SCHEMA_REGISTRY_URL})
        self._deserializer = AvroDeserializer(sr)  # no reader schema -> uses each message's writer schema
        self._consumer = Consumer({
            "bootstrap.servers": config.KAFKA_BOOTSTRAP_SERVERS,
            "group.id": config.CONSUMER_GROUP,
            "enable.auto.commit": False,         # at-least-once: we commit after the Cassandra write
            "auto.offset.reset": "earliest",
            "max.poll.interval.ms": 300000,
        })
        self._dlq = Producer({"bootstrap.servers": config.KAFKA_BOOTSTRAP_SERVERS,
                              "acks": "all", "enable.idempotence": True, "client.id": "consumer-dlq"})
        self._ctx = SerializationContext(config.KAFKA_TOPIC, MessageField.VALUE)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_lag_update = 0.0
        self.health = {"kafka_connected": False, "running": False}

    def start(self) -> None:
        self._consumer.subscribe([config.KAFKA_TOPIC])
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=15)
        self._consumer.close()

    # --------------------------------------------------------------- loop
    def _run(self) -> None:
        self.health["running"] = True
        logger.info("consumer started", extra={"fields": {
            "group": config.CONSUMER_GROUP, "topic": config.KAFKA_TOPIC}})
        while not self._stop.is_set():
            msg = self._consumer.poll(1.0)
            self._maybe_update_lag()
            if msg is None:
                continue
            if msg.error():
                logger.error("kafka error", extra={"fields": {"error": str(msg.error())}})
                continue
            self.health["kafka_connected"] = True
            self._handle(msg)

    def _handle(self, msg) -> None:
        partition, offset = msg.partition(), msg.offset()
        try:
            event = self._deserializer(msg.value(), self._ctx)
        except Exception as exc:  # noqa: BLE001 — undecodable message
            self._to_dlq(None, "DESERIALIZE_ERROR", str(exc), partition, offset, raw=msg.value())
            self._commit(msg)
            return

        started = time.perf_counter()
        try:
            result = self._store.apply_event(event, partition, offset)
            events_processed_total.labels(event["event_type"], result).inc()
            logger.info("event processed", extra={"fields": {
                "event_id": event["event_id"], "event_type": event["event_type"],
                "partition": partition, "offset": offset, "result": result}})
        except ValidationError as exc:
            self._to_dlq(event, exc.code, exc.message, partition, offset)
        except Exception as exc:  # noqa: BLE001 — Cassandra write exhausted retries
            self._to_dlq(event, "WRITE_ERROR", str(exc), partition, offset)
        finally:
            event_processing_duration_seconds.observe(time.perf_counter() - started)

        self._commit(msg)

    def _commit(self, msg) -> None:
        # commit AFTER processing -> on restart we resume from the last processed offset
        self._consumer.commit(message=msg, asynchronous=False)

    # --------------------------------------------------------------- DLQ
    def _to_dlq(self, event, error_code: str, error_reason: str, partition: int, offset: int, raw=None) -> None:
        if event is not None:
            original = json.loads(json.dumps(event, default=str))
            key = (event.get("product_id") or event.get("order_id") or event.get("event_id") or "").encode()
        else:
            import base64
            original = {"raw_base64": base64.b64encode(raw or b"").decode()}
            key = None
        payload = {
            "original_event": original,
            "error_reason": error_reason,
            "error_code": error_code,
            "failed_at": datetime.now(timezone.utc).isoformat(),
            "kafka_metadata": {"topic": config.KAFKA_TOPIC, "partition": partition, "offset": offset},
        }
        self._dlq.produce(config.DLQ_TOPIC, key=key,
                          value=json.dumps(payload, ensure_ascii=False).encode())
        self._dlq.flush(10)
        events_dlq_total.labels(error_code).inc()
        logger.warning("event sent to DLQ", extra={"fields": {
            "error_code": error_code, "error_reason": error_reason,
            "partition": partition, "offset": offset,
            "event_id": event.get("event_id") if event else None}})

    def peek_dlq(self, max_messages: int = 20, timeout: float = 5.0) -> list[dict]:
        """Read recent DLQ messages with a throwaway consumer group (for inspection/tests)."""
        import uuid
        c = Consumer({
            "bootstrap.servers": config.KAFKA_BOOTSTRAP_SERVERS,
            "group.id": f"dlq-peek-{uuid.uuid4().hex[:8]}",
            "enable.auto.commit": False,
            "auto.offset.reset": "earliest",
        })
        c.subscribe([config.DLQ_TOPIC])
        out: list[dict] = []
        deadline = time.monotonic() + timeout
        try:
            while time.monotonic() < deadline and len(out) < max_messages:
                msg = c.poll(0.5)
                if msg is None or msg.error():
                    continue
                try:
                    out.append(json.loads(msg.value()))
                except Exception:  # noqa: BLE001
                    out.append({"raw": msg.value().decode(errors="replace")})
        finally:
            c.close()
        return out

    # --------------------------------------------------------------- lag
    def _maybe_update_lag(self) -> None:
        now = time.monotonic()
        if now - self._last_lag_update < 5:
            return
        self._last_lag_update = now
        try:
            assignment = self._consumer.assignment()
            if not assignment:
                return
            positions = {tp.partition: tp.offset for tp in self._consumer.position(assignment)}
            for tp in assignment:
                _, high = self._consumer.get_watermark_offsets(tp, timeout=5, cached=False)
                pos = positions.get(tp.partition, 0)
                pos = pos if pos and pos >= 0 else 0
                lag = max(0, high - pos)
                consumer_lag.labels(tp.topic, str(tp.partition)).set(lag)
        except Exception as exc:  # noqa: BLE001 — lag is best-effort
            logger.debug("lag update failed", extra={"fields": {"error": str(exc)}})
