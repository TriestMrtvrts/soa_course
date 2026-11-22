"""Kafka producer with Avro/Schema-Registry serialization, acks=all, and retries.

Partition key: user_id. Reason — ordering of a single user's events (the
VIEW_STARTED -> PAUSED -> RESUMED -> FINISHED session sequence, progress growing)
must be preserved, and almost every metric (DAU, retention, sessions, conversion)
is computed per user. Keying by user_id sends all of a user's events to the same
partition, so per-user order is guaranteed and user-scoped reads stay local.
"""
import logging
import threading
import time
from pathlib import Path

from confluent_kafka import Producer
from confluent_kafka.schema_registry import SchemaRegistryClient
from confluent_kafka.schema_registry.avro import AvroSerializer
from confluent_kafka.serialization import MessageField, SerializationContext, StringSerializer

from app import config

logger = logging.getLogger("producer.kafka")


class PublishError(Exception):
    pass


class EventPublisher:
    def __init__(self) -> None:
        schema_str = Path(config.SCHEMA_PATH).read_text()
        self._sr = SchemaRegistryClient({"url": config.SCHEMA_REGISTRY_URL})
        # auto.register.schemas=True -> the subject movie-events-value is created /
        # versioned in Schema Registry on first publish.
        self._avro = AvroSerializer(self._sr, schema_str,
                                    conf={"auto.register.schemas": True})
        self._key = StringSerializer("utf_8")
        self._producer = Producer({
            "bootstrap.servers": config.KAFKA_BOOTSTRAP_SERVERS,
            "acks": "all",                      # wait for all in-sync replicas
            "enable.idempotence": True,         # no duplicates / no reordering on retry
            "retries": 10,
            "retry.backoff.ms": config.PUBLISH_BASE_DELAY_MS,
            "retry.backoff.max.ms": 5000,       # librdkafka does exponential backoff up to this
            "delivery.timeout.ms": 120000,
            "linger.ms": 20,
            "compression.type": "zstd",
            "client.id": "producer-service",
        })
        self._lock = threading.Lock()

    @staticmethod
    def _on_delivery(err, msg) -> None:
        if err is not None:
            logger.error("delivery failed", extra={"fields": {"error": str(err)}})

    def publish(self, event: dict) -> str:
        """Serialize + send one event. Blocks until the broker acks (or raises)."""
        value = self._avro(event, SerializationContext(config.KAFKA_TOPIC, MessageField.VALUE))
        key = self._key(event["user_id"], SerializationContext(config.KAFKA_TOPIC, MessageField.KEY))

        attempt = 0
        while True:
            attempt += 1
            try:
                with self._lock:
                    self._producer.produce(config.KAFKA_TOPIC, key=key, value=value,
                                           on_delivery=self._on_delivery)
                    # flush -> block until this message is acknowledged by acks=all
                    remaining = self._producer.flush(30)
                if remaining > 0:
                    raise PublishError(f"{remaining} message(s) not delivered within timeout")
                logger.info("published", extra={"fields": {
                    "event_id": event["event_id"], "event_type": event["event_type"],
                    "timestamp": event["timestamp"], "attempt": attempt}})
                return event["event_id"]
            except (BufferError, PublishError, Exception) as exc:  # noqa: BLE001
                if attempt >= config.PUBLISH_MAX_ATTEMPTS:
                    logger.error("publish gave up", extra={"fields": {
                        "event_id": event["event_id"], "attempts": attempt, "error": str(exc)}})
                    raise PublishError(str(exc)) from exc
                delay = (config.PUBLISH_BASE_DELAY_MS * (2 ** (attempt - 1))) / 1000.0
                logger.warning("publish retry", extra={"fields": {
                    "event_id": event["event_id"], "attempt": attempt, "sleep_s": round(delay, 3),
                    "error": str(exc)}})
                self._producer.poll(0)
                time.sleep(delay)

    def close(self) -> None:
        self._producer.flush(10)
