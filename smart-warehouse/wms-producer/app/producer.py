"""Kafka producer with Avro + Schema Registry. Keeps two serializers (v1 / v2) that
register under the same subject `warehouse-events-value`, so both schema versions end
up in the registry and both can be produced to one topic (task 10).

Partition key: product_id (fallback order_id). Reason — all events for one product must
stay ordered within a partition so inventory math is applied in a stable per-product
order; order-only events are keyed by order_id.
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

logger = logging.getLogger("wms.producer")


class PublishError(Exception):
    pass


class EventPublisher:
    def __init__(self) -> None:
        sr = SchemaRegistryClient({"url": config.SCHEMA_REGISTRY_URL})
        conf = {"auto.register.schemas": True}
        self._ser_v1 = AvroSerializer(sr, Path(config.SCHEMA_V1_PATH).read_text(), conf=conf)
        self._ser_v2 = AvroSerializer(sr, Path(config.SCHEMA_V2_PATH).read_text(), conf=conf)
        self._key = StringSerializer("utf_8")
        self._producer = Producer({
            "bootstrap.servers": config.KAFKA_BOOTSTRAP_SERVERS,
            "acks": "all",
            "enable.idempotence": True,
            "retries": 10,
            "retry.backoff.ms": config.PUBLISH_BASE_DELAY_MS,
            "retry.backoff.max.ms": 5000,
            "delivery.timeout.ms": 120000,
            "linger.ms": 10,
            "client.id": "wms-producer",
        })
        self._lock = threading.Lock()

    @staticmethod
    def _on_delivery(err, msg) -> None:
        if err is not None:
            logger.error("delivery failed", extra={"fields": {"error": str(err)}})

    def publish(self, record: dict, use_v2: bool) -> str:
        ctx = SerializationContext(config.KAFKA_TOPIC, MessageField.VALUE)
        serializer = self._ser_v2 if use_v2 else self._ser_v1
        value = serializer(record, ctx)
        partition_key = record.get("product_id") or record.get("order_id") or record["event_id"]
        key = self._key(partition_key, SerializationContext(config.KAFKA_TOPIC, MessageField.KEY))

        attempt = 0
        while True:
            attempt += 1
            try:
                with self._lock:
                    self._producer.produce(config.KAFKA_TOPIC, key=key, value=value,
                                           on_delivery=self._on_delivery)
                    remaining = self._producer.flush(30)
                if remaining > 0:
                    raise PublishError(f"{remaining} message(s) not delivered within timeout")
                logger.info("published", extra={"fields": {
                    "event_id": record["event_id"], "event_type": record["event_type"],
                    "schema_version": 2 if use_v2 else 1, "attempt": attempt}})
                return record["event_id"]
            except Exception as exc:  # noqa: BLE001
                if attempt >= config.PUBLISH_MAX_ATTEMPTS:
                    logger.error("publish gave up", extra={"fields": {
                        "event_id": record["event_id"], "attempts": attempt, "error": str(exc)}})
                    raise PublishError(str(exc)) from exc
                delay = (config.PUBLISH_BASE_DELAY_MS * (2 ** (attempt - 1))) / 1000.0
                self._producer.poll(0)
                time.sleep(delay)

    def close(self) -> None:
        self._producer.flush(10)
