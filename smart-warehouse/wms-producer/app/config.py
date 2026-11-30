import os

KAFKA_BOOTSTRAP_SERVERS = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092")
SCHEMA_REGISTRY_URL = os.getenv("SCHEMA_REGISTRY_URL", "http://localhost:8086")
KAFKA_TOPIC = os.getenv("KAFKA_TOPIC", "warehouse-events")

SCHEMA_V1_PATH = os.getenv("SCHEMA_V1_PATH", "schemas/warehouse_event_v1.avsc")
SCHEMA_V2_PATH = os.getenv("SCHEMA_V2_PATH", "schemas/warehouse_event_v2.avsc")

PUBLISH_MAX_ATTEMPTS = int(os.getenv("PUBLISH_MAX_ATTEMPTS", "5"))
PUBLISH_BASE_DELAY_MS = int(os.getenv("PUBLISH_BASE_DELAY_MS", "100"))
