"""Incoming HTTP event model. Validation happens here before the Avro serializer."""
import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field, field_validator


class EventType(str, Enum):
    VIEW_STARTED = "VIEW_STARTED"
    VIEW_FINISHED = "VIEW_FINISHED"
    VIEW_PAUSED = "VIEW_PAUSED"
    VIEW_RESUMED = "VIEW_RESUMED"
    LIKED = "LIKED"
    SEARCHED = "SEARCHED"


class DeviceType(str, Enum):
    MOBILE = "MOBILE"
    DESKTOP = "DESKTOP"
    TV = "TV"
    TABLET = "TABLET"


class MovieEventIn(BaseModel):
    """Event accepted over HTTP. event_id and timestamp are filled in if omitted."""
    event_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    user_id: str = Field(min_length=1, max_length=128)
    movie_id: str = Field(min_length=1, max_length=128)
    event_type: EventType
    timestamp: Optional[datetime] = None
    device_type: DeviceType
    session_id: str = Field(min_length=1, max_length=128)
    progress_seconds: Optional[int] = Field(default=None, ge=0)

    @field_validator("event_id")
    @classmethod
    def _valid_uuid(cls, v: str) -> str:
        uuid.UUID(v)  # raises -> 422 for a non-UUID event_id
        return v

    def to_avro(self) -> dict:
        ts = self.timestamp or datetime.now(timezone.utc)
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return {
            "event_id": self.event_id,
            "user_id": self.user_id,
            "movie_id": self.movie_id,
            "event_type": self.event_type.value,
            "timestamp": int(ts.timestamp() * 1000),  # epoch millis (Avro timestamp-millis)
            "device_type": self.device_type.value,
            "session_id": self.session_id,
            "progress_seconds": self.progress_seconds,
        }
