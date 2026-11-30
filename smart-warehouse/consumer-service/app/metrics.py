"""Prometheus metrics for the consumer (exposed on /metrics)."""
from prometheus_client import Counter, Gauge, Histogram

consumer_lag = Gauge(
    "consumer_lag", "Lag between the partition HEAD and the consumer position", ["topic", "partition"])

events_processed_total = Counter(
    "events_processed_total", "Events successfully processed", ["event_type", "result"])

event_processing_duration_seconds = Histogram(
    "event_processing_duration_seconds", "Time to process one event",
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0))

cassandra_write_errors_total = Counter(
    "cassandra_write_errors_total", "Failed Cassandra writes")

events_dlq_total = Counter(
    "events_dlq_total", "Events routed to the Dead Letter Queue", ["error_code"])
