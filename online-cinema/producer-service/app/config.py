import os

KAFKA_BOOTSTRAP_SERVERS = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092")
SCHEMA_REGISTRY_URL = os.getenv("SCHEMA_REGISTRY_URL", "http://localhost:8085")
KAFKA_TOPIC = os.getenv("KAFKA_TOPIC", "movie-events")
SCHEMA_PATH = os.getenv("SCHEMA_PATH", "schemas/movie_event.avsc")

# Application-level publish retry (on top of librdkafka's own retries/backoff).
PUBLISH_MAX_ATTEMPTS = int(os.getenv("PUBLISH_MAX_ATTEMPTS", "5"))
PUBLISH_BASE_DELAY_MS = int(os.getenv("PUBLISH_BASE_DELAY_MS", "100"))

# Background synthetic generator.
GENERATOR_ENABLED = os.getenv("GENERATOR_ENABLED", "false").lower() == "true"
GENERATOR_SESSIONS_PER_MINUTE = int(os.getenv("GENERATOR_SESSIONS_PER_MINUTE", "30"))
