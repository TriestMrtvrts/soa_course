import os

KAFKA_BOOTSTRAP_SERVERS = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092")
SCHEMA_REGISTRY_URL = os.getenv("SCHEMA_REGISTRY_URL", "http://localhost:8086")
KAFKA_TOPIC = os.getenv("KAFKA_TOPIC", "warehouse-events")
DLQ_TOPIC = os.getenv("DLQ_TOPIC", "warehouse-events-dlq")
CONSUMER_GROUP = os.getenv("CONSUMER_GROUP", "warehouse-state-consumer")

CASSANDRA_CONTACT_POINTS = os.getenv("CASSANDRA_CONTACT_POINTS", "localhost").split(",")
CASSANDRA_PORT = int(os.getenv("CASSANDRA_PORT", "9042"))
CASSANDRA_DC = os.getenv("CASSANDRA_DC", "datacenter1")
CASSANDRA_KEYSPACE = os.getenv("CASSANDRA_KEYSPACE", "warehouse")
CASSANDRA_REPLICATION_FACTOR = int(os.getenv("CASSANDRA_REPLICATION_FACTOR", "3"))

# Consistency levels (see README for the read trade-off).
WRITE_CONSISTENCY = os.getenv("WRITE_CONSISTENCY", "QUORUM")
READ_CONSISTENCY = os.getenv("READ_CONSISTENCY", "QUORUM")

# Retry for the Cassandra write of one event before it is routed to the DLQ.
CASSANDRA_WRITE_ATTEMPTS = int(os.getenv("CASSANDRA_WRITE_ATTEMPTS", "3"))
CASSANDRA_WRITE_BACKOFF_MS = int(os.getenv("CASSANDRA_WRITE_BACKOFF_MS", "200"))
