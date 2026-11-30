"""Incoming HTTP event model. Minimal structural validation only — business
validation (e.g. negative quantity) is intentionally left to the consumer so that
invalid events reach the Dead Letter Queue (task 7)."""
import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import List, Optional

from pydantic import BaseModel, Field, field_validator


class EventType(str, Enum):
    PRODUCT_RECEIVED = "PRODUCT_RECEIVED"
    PRODUCT_SHIPPED = "PRODUCT_SHIPPED"
    PRODUCT_MOVED = "PRODUCT_MOVED"
    PRODUCT_RESERVED = "PRODUCT_RESERVED"
    PRODUCT_RELEASED = "PRODUCT_RELEASED"
    INVENTORY_COUNTED = "INVENTORY_COUNTED"
    ORDER_CREATED = "ORDER_CREATED"
    ORDER_COMPLETED = "ORDER_COMPLETED"


class OrderItem(BaseModel):
    product_id: str
    zone_id: str
    quantity: int


class WarehouseEventIn(BaseModel):
    event_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    event_type: EventType
    event_timestamp: Optional[datetime] = None
    product_id: Optional[str] = None
    zone_id: Optional[str] = None
    from_zone_id: Optional[str] = None
    to_zone_id: Optional[str] = None
    quantity: Optional[int] = None
    counted_quantity: Optional[int] = None
    order_id: Optional[str] = None
    items: Optional[List[OrderItem]] = None
    supplier_id: Optional[str] = None  # presence -> serialized with schema v2

    @field_validator("event_id")
    @classmethod
    def _valid_uuid(cls, v: str) -> str:
        uuid.UUID(v)
        return v

    def to_avro(self) -> dict:
        ts = self.event_timestamp or datetime.now(timezone.utc)
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        record = {
            "event_id": self.event_id,
            "event_type": self.event_type.value,
            "event_timestamp": ts,  # fastavro encodes datetime -> timestamp-millis
            "product_id": self.product_id,
            "zone_id": self.zone_id,
            "from_zone_id": self.from_zone_id,
            "to_zone_id": self.to_zone_id,
            "quantity": self.quantity,
            "counted_quantity": self.counted_quantity,
            "order_id": self.order_id,
            "items": [i.model_dump() for i in self.items] if self.items is not None else None,
        }
        if self.use_v2:
            record["supplier_id"] = self.supplier_id
        return record

    @property
    def use_v2(self) -> bool:
        return self.supplier_id is not None
