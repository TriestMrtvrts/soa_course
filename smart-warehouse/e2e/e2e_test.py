"""End-to-end checks for Smart Warehouse (stdlib only).

Run from smart-warehouse/ after `docker compose up` (wait until all services are healthy):

    python3 e2e/e2e_test.py

Covers defense scenarios 1-5, 7 (DLQ), monitoring, and 8 (schema evolution).
Re-runnable: ids are suffixed per run; the idempotency case deliberately reuses an event_id.
Cluster fault-tolerance (scenario 6) is a manual step — see the README / Makefile.
"""
import json
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone

PRODUCER = "http://localhost:8092"
CONSUMER = "http://localhost:8093"
REGISTRY = "http://localhost:8086"
RUN = uuid.uuid4().hex[:6]
BASE_TS = datetime(2026, 4, 1, 12, 0, 0, tzinfo=timezone.utc)
passed = 0


def http(url, method="GET", body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, method=method, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except ValueError:
            return e.code, {}


def emit(event_type, ts_offset_sec=0, **fields):
    ts = (BASE_TS + timedelta(seconds=ts_offset_sec)).isoformat()
    body = {"event_type": event_type, "event_timestamp": ts, **fields}
    status, payload = http(f"{PRODUCER}/events", "POST", body)
    assert status == 202, f"produce failed: {status} {payload}"
    return payload["event_id"]


def ok(name, cond, detail=""):
    global passed
    print(f"[{'OK ' if cond else 'FAIL'}] {name}{(' — ' + detail) if detail else ''}")
    if not cond:
        sys.exit(1)
    passed += 1


def wait_until(desc, predicate, timeout=40):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(1)
    ok(desc, False, f"timeout; last={last}")


def cell(p, z):
    return http(f"{CONSUMER}/inventory/{p}/{z}")[1]


def product(p):
    return http(f"{CONSUMER}/inventory/{p}")[1]


# ============================================================ Scenario 1: basic cycle
print("--- Scenario 1: basic warehouse cycle")
P1, ZA, ZB = f"SKU-{RUN}-001", f"ZONE-{RUN}-A", f"ZONE-{RUN}-B"

emit("PRODUCT_RECEIVED", 0, product_id=P1, zone_id=ZA, quantity=100)
wait_until("received 100 in ZONE-A", lambda: cell(P1, ZA).get("available") == 100)
ok("inventory_by_product total = 100", product(P1)["total_available"] == 100)
zone_a = http(f"{CONSUMER}/zone/{ZA}")[1]
ok("inventory_by_zone shows the product", any(x["product_id"] == P1 and x["available"] == 100 for x in zone_a["products"]))

emit("PRODUCT_RESERVED", 10, product_id=P1, zone_id=ZA, quantity=30)
wait_until("reserved 30", lambda: cell(P1, ZA).get("available") == 70)
c = cell(P1, ZA)
ok("available=70 reserved=30 after reserve", c["available"] == 70 and c["reserved"] == 30, str(c))

emit("PRODUCT_MOVED", 20, product_id=P1, from_zone_id=ZA, to_zone_id=ZB, quantity=20)
wait_until("moved 20 to ZONE-B", lambda: cell(P1, ZB).get("available") == 20)
ok("ZONE-A available=50 after move", cell(P1, ZA)["available"] == 50, str(cell(P1, ZA)))

emit("PRODUCT_SHIPPED", 30, product_id=P1, zone_id=ZA, quantity=10)
wait_until("shipped 10 from ZONE-A", lambda: cell(P1, ZA).get("available") == 40)

O1 = f"ORD-{RUN}-1"
emit("ORDER_CREATED", 40, order_id=O1, items=[{"product_id": P1, "zone_id": ZA, "quantity": 15}])
wait_until("order reserved 15", lambda: cell(P1, ZA).get("reserved") == 45)
c = cell(P1, ZA)
ok("after ORDER_CREATED available=25 reserved=45", c["available"] == 25 and c["reserved"] == 45, str(c))
ok("order status CREATED", http(f"{CONSUMER}/orders/{O1}")[1]["status"] == "CREATED")

emit("ORDER_COMPLETED", 50, order_id=O1)
wait_until("order completed releases reserve", lambda: cell(P1, ZA).get("reserved") == 30)
c = cell(P1, ZA)
ok("after ORDER_COMPLETED reserved=30 available=25", c["reserved"] == 30 and c["available"] == 25, str(c))
ok("order status COMPLETED", http(f"{CONSUMER}/orders/{O1}")[1]["status"] == "COMPLETED")

# ============================================================ Scenario 2: idempotency
print("\n--- Scenario 2: idempotency (duplicate event_id)")
P2 = f"SKU-{RUN}-002"
dup_id = str(uuid.uuid4())
body = {"event_id": dup_id, "event_type": "PRODUCT_RECEIVED", "product_id": P2, "zone_id": ZA,
        "quantity": 50, "event_timestamp": (BASE_TS + timedelta(seconds=60)).isoformat()}
http(f"{PRODUCER}/events", "POST", body)
wait_until("first copy applied (50)", lambda: cell(P2, ZA).get("available") == 50)
http(f"{PRODUCER}/events", "POST", body)   # exact duplicate
time.sleep(5)
ok("duplicate did not double (still 50)", cell(P2, ZA)["available"] == 50, str(cell(P2, ZA)))

# ============================================================ Scenario 3: table consistency
print("\n--- Scenario 3: denormalized tables stay consistent")
P3 = f"SKU-{RUN}-003"
emit("PRODUCT_RECEIVED", 70, product_id=P3, zone_id=ZA, quantity=100)
wait_until("P3 received", lambda: cell(P3, ZA).get("available") == 100)
by_zone = http(f"{CONSUMER}/zone/{ZA}")[1]
ok("product_zone, product, and zone all = 100",
   cell(P3, ZA)["available"] == 100 and product(P3)["total_available"] == 100
   and any(x["product_id"] == P3 and x["available"] == 100 for x in by_zone["products"]))

# ============================================================ Scenario 4: out-of-order
print("\n--- Scenario 4: out-of-order events")
P4 = f"SKU-{RUN}-004"
emit("PRODUCT_RECEIVED", 0, product_id=P4, zone_id=ZA, quantity=100)     # 12:00
emit("PRODUCT_SHIPPED", 300, product_id=P4, zone_id=ZA, quantity=20)     # 12:05
wait_until("P4 available 80", lambda: cell(P4, ZA).get("available") == 80)
emit("PRODUCT_RECEIVED", 120, product_id=P4, zone_id=ZA, quantity=50)    # 12:02 (older than 12:05)
time.sleep(5)
ok("stale event ignored (still 80)", cell(P4, ZA)["available"] == 80, str(cell(P4, ZA)))

# ============================================================ Scenario 5: DLQ
print("\n--- Scenario 5: Dead Letter Queue")
P5 = f"SKU-{RUN}-005"
bad_id = emit("PRODUCT_SHIPPED", 80, product_id=P5, zone_id=ZA, quantity=-5)  # invalid
emit("PRODUCT_RECEIVED", 90, product_id=P5, zone_id=ZA, quantity=10)          # valid, after invalid
wait_until("valid event after invalid still processed", lambda: cell(P5, ZA).get("available") == 10)

def _dlq_has():
    msgs = http(f"{CONSUMER}/dlq?max=50")[1]["messages"]
    return next((m for m in msgs if m.get("original_event", {}).get("event_id") == bad_id), None)

found = wait_until("invalid event landed in DLQ", _dlq_has, timeout=20)
ok("DLQ entry has error_code + reason + metadata",
   found["error_code"] == "INVALID_QUANTITY" and "kafka_metadata" in found and "failed_at" in found, str(found))

# ============================================================ Monitoring (scenario 7)
print("\n--- Monitoring: health + metrics")
ok("consumer /health is 200", http(f"{CONSUMER}/health")[0] == 200)
with urllib.request.urlopen(f"{CONSUMER}/metrics", timeout=15) as r:
    metrics_text = r.read().decode()
ok("/metrics exposes events_processed_total", "events_processed_total" in metrics_text)
ok("/metrics exposes consumer_lag", "consumer_lag" in metrics_text)
ok("/metrics exposes event_processing_duration_seconds", "event_processing_duration_seconds" in metrics_text)

# ============================================================ Scenario 8: schema evolution
print("\n--- Scenario 8: schema evolution (v1 + v2)")
PV1, PV2 = f"SKU-{RUN}-V1", f"SKU-{RUN}-V2"
emit("PRODUCT_RECEIVED", 100, product_id=PV1, zone_id=ZA, quantity=10)                      # v1, no supplier
emit("PRODUCT_RECEIVED", 110, product_id=PV2, zone_id=ZA, quantity=10, supplier_id="SUP-001")  # v2
wait_until("v1 received", lambda: cell(PV1, ZA).get("available") == 10)
wait_until("v2 received", lambda: cell(PV2, ZA).get("available") == 10)
v1_sup = next(z["supplier_id"] for z in product(PV1)["zones"] if z["zone_id"] == ZA)
v2_sup = next(z["supplier_id"] for z in product(PV2)["zones"] if z["zone_id"] == ZA)
ok("v1 record has supplier_id = null", v1_sup is None, str(v1_sup))
ok("v2 record has supplier_id = SUP-001", v2_sup == "SUP-001", str(v2_sup))

versions = http(f"{REGISTRY}/subjects/warehouse-events-value/versions")[1]
ok("Schema Registry holds >= 2 versions of the subject", isinstance(versions, list) and len(versions) >= 2, str(versions))

print(f"\nAll {passed} checks passed")
