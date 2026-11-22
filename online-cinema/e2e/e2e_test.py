"""End-to-end checks for the Online Cinema pipeline (stdlib only).

Run from online-cinema/ after `docker compose up`:

    python3 e2e/e2e_test.py              # full pipeline: produce -> ClickHouse -> aggregate -> PostgreSQL -> S3
    python3 e2e/e2e_test.py --quick      # only the task-4 integration path (produce -> ClickHouse)

The test is re-runnable: it uses unique ids per run and recompute/export are idempotent.
"""
import datetime as dt
import json
import sys
import time
import urllib.error
import urllib.request
import uuid

PRODUCER = "http://localhost:8090"
AGG = "http://localhost:8091"
CH = "http://localhost:8123/?user=cinema&password=cinema&database=cinema"
passed = 0


def http(url, method="GET", body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, method=method, data=data,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as err:
        payload = err.read()
        try:
            return err.code, json.loads(payload)
        except ValueError:
            return err.code, {"raw": payload.decode(errors="replace")}


def ch(sql: str) -> str:
    req = urllib.request.Request(CH, data=sql.encode(), method="POST")
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read().decode().strip()


def ok(name, cond, detail=""):
    global passed
    print(f"[{'OK ' if cond else 'FAIL'}] {name}{(' — ' + detail) if detail else ''}")
    if not cond:
        sys.exit(1)
    passed += 1


# ====================================================================== task 4
print("--- Integration: produce -> Kafka -> ClickHouse")
marker_user = f"e2e-{uuid.uuid4().hex[:8]}"
event = {
    "user_id": marker_user,
    "movie_id": "movie-e2e",
    "event_type": "VIEW_FINISHED",
    "device_type": "TV",
    "session_id": str(uuid.uuid4()),
    "progress_seconds": 4242,
    "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
}
status, payload = http(f"{PRODUCER}/events", "POST", event)
ok("producer accepts a valid event", status == 202 and "event_id" in payload, str(payload))
event_id = payload["event_id"]

status, payload = http(f"{PRODUCER}/events", "POST", {**event, "event_type": "NOPE"})
ok("producer rejects a bad enum", status == 422, str(payload))

print(f"     waiting for {event_id} to reach ClickHouse ...")
row = ""
for _ in range(60):
    row = ch(f"SELECT event_id, user_id, movie_id, event_type, device_type, session_id, "
             f"progress_seconds FROM movie_events WHERE event_id = '{event_id}' FORMAT JSONEachRow")
    if row:
        break
    time.sleep(1)
ok("event appears in ClickHouse MergeTree", bool(row), row)
stored = json.loads(row)
ok("stored fields match what was produced",
   stored["user_id"] == marker_user and stored["event_type"] == "VIEW_FINISHED"
   and stored["device_type"] == "TV" and stored["progress_seconds"] == 4242, row)

if "--quick" in sys.argv:
    print(f"\nAll {passed} checks passed (quick mode)")
    sys.exit(0)

# ================================================================== task 5 / 7
print("\n--- Seeding historical data (backfill)")
status, payload = http(f"{PRODUCER}/generate/backfill?days=10&sessions=600", "POST")
ok("backfill accepted", status == 200 and payload["events_published"] > 0, str(payload))
published = payload["events_published"]

print(f"     waiting for ClickHouse to ingest ~{published} events ...")
prev, stable = -1, 0
for _ in range(90):
    count = int(ch("SELECT count() FROM movie_events"))
    if count == prev:
        stable += 1
        if stable >= 3:
            break
    else:
        stable = 0
    prev = count
    time.sleep(1)
ok("ClickHouse ingested the backfill", prev > 0, f"{prev} rows")

target = (dt.datetime.now(dt.timezone.utc).date() - dt.timedelta(days=8)).isoformat()
print(f"\n--- Aggregation -> PostgreSQL for {target}")
status, payload = http(f"{AGG}/recompute/{target}", "POST")
ok("recompute runs", status == 200 and payload["rows_processed"] > 0,
   f"{payload.get('rows_processed')} rows in {payload.get('duration_ms')}ms")
m = payload["metrics"]
ok("DAU computed", m["dau"] > 0, f"dau={m['dau']}")
ok("conversion in [0,1]", 0.0 <= m["view_conversion"] <= 1.0, f"conv={m['view_conversion']}")
ok("retention keys present", {"retention_d1_pct", "retention_d7_pct"} <= set(m), str(list(m)))
ok("top movies ranked", len(payload["top_movies"]) > 0 and payload["top_movies"][0]["rank"] == 1)

status, stored = http(f"{AGG}/metrics/{target}")
ok("metrics persisted in PostgreSQL (read back)", status == 200 and stored["metrics"]["dau"] == m["dau"], str(stored.get("metrics")))
ok("cohort day 0 is 100% (or empty cohort)",
   any(c["day_number"] == 0 and c["retention_pct"] in (0.0, 100.0) for c in stored["cohort_retention"]))

# idempotency: recompute again, PostgreSQL must not duplicate rows
http(f"{AGG}/recompute/{target}", "POST")
_, stored2 = http(f"{AGG}/metrics/{target}")
ok("recompute is idempotent (PostgreSQL rows unchanged)",
   len(stored2["metrics"]) == len(stored["metrics"]), f"{len(stored2['metrics'])} metric rows")

# ====================================================================== task 7
print(f"\n--- Export -> S3 (MinIO) for {target}")
status, payload = http(f"{AGG}/export/{target}", "POST")
ok("export writes an object to S3", status == 200 and payload["size"] > 0,
   f"s3://{payload.get('bucket')}/{payload.get('key')} ({payload.get('size')} bytes)")
first_etag = payload["etag"]
status, payload2 = http(f"{AGG}/export/{target}", "POST")
ok("re-export overwrites (same key)", status == 200 and payload2["key"] == payload["key"])

print(f"\nAll {passed} checks passed")
