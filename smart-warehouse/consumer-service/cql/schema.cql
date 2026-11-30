-- Cassandra schema for warehouse state. Applied automatically by the consumer on
-- startup (CREATE ... IF NOT EXISTS). Reference copy for review / cqlsh.
--
-- Design notes (tables are modelled per access pattern, denormalized, no JOINs):
--   inventory_by_product_zone  — partition product_id, cluster zone_id.
--        Serves  "stock of a product in a zone"  (product_id = ? AND zone_id = ?)
--        and     "stock of a product over all zones"  (product_id = ?).
--        Holds last_event_ts: the per-(product,zone) watermark for out-of-order handling.
--   inventory_by_product       — partition product_id. Aggregate totals across zones.
--   inventory_by_zone          — partition zone_id, cluster product_id. "all products in a zone".
--   orders                     — partition order_id. Order status + line items.
--   processed_events           — partition event_id. Idempotency ledger.
--   event_history              — partition product_id, clustered by time desc. Audit log.

CREATE KEYSPACE IF NOT EXISTS warehouse
  WITH replication = {'class': 'NetworkTopologyStrategy', 'datacenter1': 3};

CREATE TABLE IF NOT EXISTS warehouse.inventory_by_product_zone (
    product_id         text,
    zone_id            text,
    available_quantity bigint,
    reserved_quantity  bigint,
    supplier_id        text,          -- schema v2 (PRODUCT_RECEIVED); null for v1
    last_event_ts      timestamp,     -- watermark for out-of-order detection
    last_event_id      text,
    PRIMARY KEY ((product_id), zone_id)
);

CREATE TABLE IF NOT EXISTS warehouse.inventory_by_product (
    product_id      text PRIMARY KEY,
    total_available bigint,
    total_reserved  bigint,
    last_update     timestamp
);

CREATE TABLE IF NOT EXISTS warehouse.inventory_by_zone (
    zone_id            text,
    product_id         text,
    available_quantity bigint,
    reserved_quantity  bigint,
    last_event_ts      timestamp,
    PRIMARY KEY ((zone_id), product_id)
);

CREATE TABLE IF NOT EXISTS warehouse.orders (
    order_id     text PRIMARY KEY,
    status       text,
    items        text,              -- JSON array of {product_id, zone_id, quantity}
    last_event_ts timestamp,
    created_at   timestamp,
    completed_at timestamp
);

CREATE TABLE IF NOT EXISTS warehouse.processed_events (
    event_id    text PRIMARY KEY,
    event_type  text,
    partition   int,
    "offset"    bigint,
    processed_at timestamp
);

CREATE TABLE IF NOT EXISTS warehouse.event_history (
    product_id      text,
    event_timestamp timestamp,
    event_id        text,
    event_type      text,
    payload         text,
    PRIMARY KEY ((product_id), event_timestamp, event_id)
) WITH CLUSTERING ORDER BY (event_timestamp DESC, event_id ASC);
