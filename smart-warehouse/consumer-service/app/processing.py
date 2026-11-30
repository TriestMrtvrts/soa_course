"""Pure event -> state-change rules. Deterministic: one event always yields the same plan.

Business validation lives here and raises ValidationError, which the consumer turns into
a DLQ message. No I/O in this module (except ORDER_COMPLETED, whose line items are read
from Cassandra by the store and injected afterwards)."""
from dataclasses import dataclass, field
from typing import Optional


class ValidationError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class ZoneDelta:
    product_id: str
    zone_id: str
    d_available: int = 0
    d_reserved: int = 0
    set_available: Optional[int] = None  # INVENTORY_COUNTED: absolute target


@dataclass
class Plan:
    deltas: list[ZoneDelta] = field(default_factory=list)
    order_create: Optional[dict] = None     # {order_id, items}
    order_complete: Optional[str] = None     # order_id (deltas filled by the store)


def _require(event: dict, *fields_: str) -> None:
    for f in fields_:
        if event.get(f) in (None, ""):
            raise ValidationError("MISSING_FIELD", f"Field '{f}' is required for {event['event_type']}")


def _positive(value, name: str) -> int:
    if value is None:
        raise ValidationError("MISSING_FIELD", f"Field '{name}' is required")
    if value <= 0:
        raise ValidationError("INVALID_QUANTITY", f"Invalid {name}: {value} (must be positive)")
    return value


def plan(event: dict) -> Plan:
    et = event["event_type"]

    if et == "PRODUCT_RECEIVED":
        _require(event, "product_id", "zone_id")
        q = _positive(event.get("quantity"), "quantity")
        return Plan([ZoneDelta(event["product_id"], event["zone_id"], d_available=q)])

    if et == "PRODUCT_SHIPPED":
        _require(event, "product_id", "zone_id")
        q = _positive(event.get("quantity"), "quantity")
        return Plan([ZoneDelta(event["product_id"], event["zone_id"], d_available=-q)])

    if et == "PRODUCT_MOVED":
        _require(event, "product_id", "from_zone_id", "to_zone_id")
        q = _positive(event.get("quantity"), "quantity")
        p = event["product_id"]
        return Plan([
            ZoneDelta(p, event["from_zone_id"], d_available=-q),
            ZoneDelta(p, event["to_zone_id"], d_available=q),
        ])

    if et == "PRODUCT_RESERVED":
        _require(event, "product_id", "zone_id")
        q = _positive(event.get("quantity"), "quantity")
        return Plan([ZoneDelta(event["product_id"], event["zone_id"], d_available=-q, d_reserved=q)])

    if et == "PRODUCT_RELEASED":
        _require(event, "product_id", "zone_id")
        q = _positive(event.get("quantity"), "quantity")
        return Plan([ZoneDelta(event["product_id"], event["zone_id"], d_available=q, d_reserved=-q)])

    if et == "INVENTORY_COUNTED":
        _require(event, "product_id", "zone_id")
        cq = event.get("counted_quantity")
        if cq is None or cq < 0:
            raise ValidationError("INVALID_QUANTITY", f"Invalid counted_quantity: {cq} (must be >= 0)")
        return Plan([ZoneDelta(event["product_id"], event["zone_id"], set_available=cq)])

    if et == "ORDER_CREATED":
        _require(event, "order_id")
        items = event.get("items")
        if not items:
            raise ValidationError("MISSING_FIELD", "ORDER_CREATED requires non-empty items")
        norm = []
        deltas = []
        for i in items:
            if not i.get("product_id") or not i.get("zone_id"):
                raise ValidationError("MISSING_FIELD", "Each order item needs product_id and zone_id")
            q = _positive(i.get("quantity"), "item.quantity")
            norm.append({"product_id": i["product_id"], "zone_id": i["zone_id"], "quantity": q})
            deltas.append(ZoneDelta(i["product_id"], i["zone_id"], d_available=-q, d_reserved=q))
        return Plan(deltas, order_create={"order_id": event["order_id"], "items": norm})

    if et == "ORDER_COMPLETED":
        _require(event, "order_id")
        return Plan(order_complete=event["order_id"])

    raise ValidationError("UNKNOWN_EVENT_TYPE", f"Unknown event_type: {et}")
