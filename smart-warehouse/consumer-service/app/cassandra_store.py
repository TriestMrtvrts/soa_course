"""Cassandra access: schema bootstrap, idempotency, out-of-order guard, and the
atomic (LOGGED BATCH) multi-table write for one event."""
import json
import logging
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from cassandra import ConsistencyLevel, DriverException
from cassandra.cluster import Cluster, ExecutionProfile, EXEC_PROFILE_DEFAULT, NoHostAvailable
from cassandra.policies import DCAwareRoundRobinPolicy, TokenAwarePolicy
from cassandra.query import BatchStatement, BatchType

from app import config, processing
from app.metrics import cassandra_write_errors_total
from app.processing import Plan, ValidationError, ZoneDelta

logger = logging.getLogger("consumer.cassandra")

_CL = {"ONE": ConsistencyLevel.ONE, "TWO": ConsistencyLevel.TWO, "QUORUM": ConsistencyLevel.QUORUM,
       "LOCAL_QUORUM": ConsistencyLevel.LOCAL_QUORUM, "LOCAL_ONE": ConsistencyLevel.LOCAL_ONE,
       "ALL": ConsistencyLevel.ALL}

SCHEMA_FILE = Path(__file__).resolve().parent.parent / "cql" / "schema.cql"


def _naive_utc(ts: datetime) -> datetime:
    if ts.tzinfo is not None:
        ts = ts.astimezone(timezone.utc).replace(tzinfo=None)
    return ts


class CassandraStore:
    def __init__(self) -> None:
        self._write_cl = _CL[config.WRITE_CONSISTENCY]
        self._read_cl = _CL[config.READ_CONSISTENCY]
        profile = ExecutionProfile(
            load_balancing_policy=TokenAwarePolicy(DCAwareRoundRobinPolicy(local_dc=config.CASSANDRA_DC)),
            request_timeout=20)
        self._cluster = Cluster(
            contact_points=config.CASSANDRA_CONTACT_POINTS, port=config.CASSANDRA_PORT,
            execution_profiles={EXEC_PROFILE_DEFAULT: profile})
        self._session = self._connect_with_retry()
        self._apply_schema()
        self._session.set_keyspace(config.CASSANDRA_KEYSPACE)
        self._prepare()

    # ------------------------------------------------------------- bootstrap
    def _connect_with_retry(self, attempts: int = 30):
        for i in range(attempts):
            try:
                return self._cluster.connect()
            except NoHostAvailable as exc:
                logger.warning("waiting for Cassandra", extra={"fields": {"attempt": i + 1, "error": str(exc)}})
                time.sleep(5)
        raise RuntimeError("Cassandra not reachable")

    def _apply_schema(self) -> None:
        # strip -- comments first (inline comments may contain ';', which would break the split)
        raw = SCHEMA_FILE.read_text()
        code = "\n".join(line.split("--", 1)[0] for line in raw.splitlines())
        for stmt in (s.strip() for s in code.split(";")):
            if stmt:
                self._session.execute(stmt)
        logger.info("cassandra schema ready")

    def _prepare(self) -> None:
        s = self._session
        self._q_processed = s.prepare("SELECT event_id FROM processed_events WHERE event_id = ?")
        self._q_inv = s.prepare(
            "SELECT available_quantity, reserved_quantity FROM inventory_by_product_zone "
            "WHERE product_id = ? AND zone_id = ?")
        self._q_last_ts = s.prepare(
            "SELECT last_event_ts FROM inventory_by_product_zone WHERE product_id = ? AND zone_id = ?")
        self._q_product = s.prepare(
            "SELECT total_available, total_reserved FROM inventory_by_product WHERE product_id = ?")
        self._q_order = s.prepare("SELECT status, items FROM orders WHERE order_id = ?")
        for q in (self._q_processed, self._q_inv, self._q_last_ts, self._q_product, self._q_order):
            q.consistency_level = self._read_cl

        self._u_pz = s.prepare(
            "UPDATE inventory_by_product_zone SET available_quantity = ?, reserved_quantity = ?, "
            "last_event_ts = ?, last_event_id = ? WHERE product_id = ? AND zone_id = ?")
        self._u_pz_supplier = s.prepare(
            "UPDATE inventory_by_product_zone SET available_quantity = ?, reserved_quantity = ?, "
            "last_event_ts = ?, last_event_id = ?, supplier_id = ? WHERE product_id = ? AND zone_id = ?")
        self._u_zone = s.prepare(
            "UPDATE inventory_by_zone SET available_quantity = ?, reserved_quantity = ?, "
            "last_event_ts = ? WHERE zone_id = ? AND product_id = ?")
        self._u_product = s.prepare(
            "UPDATE inventory_by_product SET total_available = ?, total_reserved = ?, last_update = ? "
            "WHERE product_id = ?")
        self._i_history = s.prepare(
            "INSERT INTO event_history (product_id, event_timestamp, event_id, event_type, payload) "
            "VALUES (?, ?, ?, ?, ?)")
        self._i_order = s.prepare(
            "INSERT INTO orders (order_id, status, items, last_event_ts, created_at, completed_at) "
            "VALUES (?, ?, ?, ?, ?, ?)")
        self._u_order = s.prepare(
            "UPDATE orders SET status = ?, last_event_ts = ?, completed_at = ? WHERE order_id = ?")
        self._i_processed = s.prepare(
            'INSERT INTO processed_events (event_id, event_type, partition, "offset", processed_at) '
            "VALUES (?, ?, ?, ?, ?)")

    def ping(self) -> bool:
        self._session.execute("SELECT now() FROM system.local")
        return True

    # ------------------------------------------------- read API (for verification)
    def get_inventory_by_product(self, product_id: str) -> dict:
        totals = self._session.execute(self._q_product, (product_id,)).one()
        zones = self._session.execute(
            "SELECT zone_id, available_quantity, reserved_quantity, supplier_id, last_event_ts "
            "FROM inventory_by_product_zone WHERE product_id = %s", (product_id,))
        return {
            "product_id": product_id,
            "total_available": totals.total_available if totals else 0,
            "total_reserved": totals.total_reserved if totals else 0,
            "zones": [{"zone_id": z.zone_id, "available": z.available_quantity,
                       "reserved": z.reserved_quantity, "supplier_id": z.supplier_id,
                       "last_event_ts": z.last_event_ts.isoformat() if z.last_event_ts else None}
                      for z in zones],
        }

    def get_inventory_cell(self, product_id: str, zone_id: str) -> dict:
        avail, reserved = self._inv(product_id, zone_id)
        return {"product_id": product_id, "zone_id": zone_id, "available": avail, "reserved": reserved}

    def get_zone(self, zone_id: str) -> dict:
        rows = self._session.execute(
            "SELECT product_id, available_quantity, reserved_quantity FROM inventory_by_zone WHERE zone_id = %s",
            (zone_id,))
        return {"zone_id": zone_id, "products": [
            {"product_id": r.product_id, "available": r.available_quantity, "reserved": r.reserved_quantity}
            for r in rows]}

    def get_order(self, order_id: str):
        row = self._session.execute(
            "SELECT order_id, status, items, created_at, completed_at FROM orders WHERE order_id = %s",
            (order_id,)).one()
        if row is None:
            return None
        return {"order_id": row.order_id, "status": row.status,
                "items": json.loads(row.items) if row.items else [],
                "created_at": row.created_at.isoformat() if row.created_at else None,
                "completed_at": row.completed_at.isoformat() if row.completed_at else None}

    def shutdown(self) -> None:
        self._cluster.shutdown()

    # ------------------------------------------------------------- reads
    def _is_processed(self, event_id: str) -> bool:
        return self._session.execute(self._q_processed, (event_id,)).one() is not None

    def _inv(self, product_id: str, zone_id: str) -> tuple[int, int]:
        row = self._session.execute(self._q_inv, (product_id, zone_id)).one()
        return (row.available_quantity or 0, row.reserved_quantity or 0) if row else (0, 0)

    def _last_ts(self, product_id: str, zone_id: str):
        row = self._session.execute(self._q_last_ts, (product_id, zone_id)).one()
        return row.last_event_ts if row else None

    def _product_totals(self, product_id: str) -> tuple[int, int]:
        row = self._session.execute(self._q_product, (product_id,)).one()
        return (row.total_available or 0, row.total_reserved or 0) if row else (0, 0)

    # ------------------------------------------------------------- apply
    def apply_event(self, event: dict, partition: int, offset: int) -> str:
        """Returns APPLIED | DUPLICATE | STALE. Raises ValidationError / Cassandra errors."""
        event_id = event["event_id"]
        if self._is_processed(event_id):
            return "DUPLICATE"

        plan: Plan = processing.plan(event)  # may raise ValidationError

        if plan.order_complete:
            order = self._session.execute(self._q_order, (plan.order_complete,)).one()
            if order is None:
                raise ValidationError("ORDER_NOT_FOUND", f"Order {plan.order_complete} does not exist")
            items = json.loads(order.items) if order.items else []
            plan.deltas = [ZoneDelta(i["product_id"], i["zone_id"], d_reserved=-i["quantity"]) for i in items]

        ts = _naive_utc(event["event_timestamp"])

        # merge deltas that target the same (product, zone)
        merged: dict[tuple[str, str], ZoneDelta] = {}
        for d in plan.deltas:
            key = (d.product_id, d.zone_id)
            if key in merged and d.set_available is None:
                merged[key].d_available += d.d_available
                merged[key].d_reserved += d.d_reserved
            else:
                merged[key] = ZoneDelta(d.product_id, d.zone_id, d.d_available, d.d_reserved, d.set_available)

        # out-of-order guard: ignore the whole event if it is older than any touched entity
        for (product_id, zone_id) in merged:
            last = self._last_ts(product_id, zone_id)
            if last is not None and ts < last:
                logger.info("stale event ignored", extra={"fields": {
                    "event_id": event_id, "event_type": event["event_type"],
                    "event_ts": ts.isoformat(), "last_ts": last.isoformat()}})
                self._session.execute(self._i_processed,
                                      (event_id, event["event_type"], partition, offset, datetime.utcnow()))
                return "STALE"

        # compute new values + per-product net deltas
        new_values: dict[tuple[str, str], tuple[int, int]] = {}
        product_delta: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        for (product_id, zone_id), d in merged.items():
            avail, reserved = self._inv(product_id, zone_id)
            if d.set_available is not None:
                new_avail, eff_avail = d.set_available, d.set_available - avail
            else:
                new_avail, eff_avail = avail + d.d_available, d.d_available
            new_reserved = reserved + d.d_reserved
            if new_avail < 0 or new_reserved < 0:
                raise ValidationError(
                    "INSUFFICIENT_STOCK",
                    f"{event['event_type']} would drive {product_id}@{zone_id} negative "
                    f"(available={new_avail}, reserved={new_reserved})")
            new_values[(product_id, zone_id)] = (new_avail, new_reserved)
            product_delta[product_id][0] += eff_avail
            product_delta[product_id][1] += d.d_reserved

        self._write_batch(event, ts, partition, offset, merged, new_values, product_delta, plan)
        return "APPLIED"

    def _write_batch(self, event, ts, partition, offset, merged, new_values, product_delta, plan) -> None:
        event_id, event_type = event["event_id"], event["event_type"]
        supplier_id = event.get("supplier_id")
        now = datetime.utcnow()

        attempt = 0
        while True:
            attempt += 1
            try:
                batch = BatchStatement(batch_type=BatchType.LOGGED, consistency_level=self._write_cl)
                for (product_id, zone_id), (new_avail, new_reserved) in new_values.items():
                    if event_type == "PRODUCT_RECEIVED" and supplier_id is not None:
                        batch.add(self._u_pz_supplier,
                                  (new_avail, new_reserved, ts, event_id, supplier_id, product_id, zone_id))
                    else:
                        batch.add(self._u_pz, (new_avail, new_reserved, ts, event_id, product_id, zone_id))
                    batch.add(self._u_zone, (new_avail, new_reserved, ts, zone_id, product_id))
                    batch.add(self._i_history,
                              (product_id, ts, event_id, event_type, json.dumps(event, default=str)))

                for product_id, (d_avail, d_reserved) in product_delta.items():
                    ta, tr = self._product_totals(product_id)
                    batch.add(self._u_product, (ta + d_avail, tr + d_reserved, now, product_id))

                if plan.order_create:
                    batch.add(self._i_order, (plan.order_create["order_id"], "CREATED",
                                              json.dumps(plan.order_create["items"]), ts, now, None))
                if plan.order_complete:
                    batch.add(self._u_order, ("COMPLETED", ts, now, plan.order_complete))

                batch.add(self._i_processed, (event_id, event_type, partition, offset, now))
                self._session.execute(batch)
                return
            except (DriverException, NoHostAvailable) as exc:
                cassandra_write_errors_total.inc()
                if attempt >= config.CASSANDRA_WRITE_ATTEMPTS:
                    logger.error("cassandra batch failed", extra={"fields": {
                        "event_id": event_id, "attempts": attempt, "error": str(exc)}})
                    raise
                delay = (config.CASSANDRA_WRITE_BACKOFF_MS * (2 ** (attempt - 1))) / 1000.0
                logger.warning("cassandra batch retry", extra={"fields": {
                    "event_id": event_id, "attempt": attempt, "sleep_s": round(delay, 3), "error": str(exc)}})
                time.sleep(delay)
