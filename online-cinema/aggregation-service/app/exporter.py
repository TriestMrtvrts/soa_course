"""Daily export of aggregates from PostgreSQL to S3 (MinIO).

Object layout:  s3://<bucket>/daily/YYYY-MM-DD/aggregates.json
A repeated export for the same date overwrites the object (no duplicates).
"""
import datetime as dt
import json
import logging
import time

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from app import config
from app.postgres_store import PostgresStore

logger = logging.getLogger("aggregation.exporter")


class S3Exporter:
    def __init__(self, store: PostgresStore) -> None:
        self._store = store
        self._s3 = boto3.client(
            "s3",
            endpoint_url=config.S3_ENDPOINT_URL,
            aws_access_key_id=config.S3_ACCESS_KEY,
            aws_secret_access_key=config.S3_SECRET_KEY,
            region_name=config.S3_REGION,
            config=Config(signature_version="s3v4", retries={"max_attempts": 3, "mode": "standard"}),
        )
        self._ensure_bucket()

    def _ensure_bucket(self) -> None:
        try:
            self._s3.head_bucket(Bucket=config.S3_BUCKET)
        except ClientError:
            self._s3.create_bucket(Bucket=config.S3_BUCKET)
            logger.info("bucket created", extra={"fields": {"bucket": config.S3_BUCKET}})

    def ping(self) -> bool:
        self._s3.head_bucket(Bucket=config.S3_BUCKET)
        return True

    def export(self, day: dt.date) -> dict:
        payload = self._store.read_day(day)
        payload["exported_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
        body = json.dumps(payload, ensure_ascii=False, indent=2, default=str).encode("utf-8")
        key = f"daily/{day.isoformat()}/aggregates.json"

        attempt = 0
        while True:
            attempt += 1
            try:
                self._s3.put_object(Bucket=config.S3_BUCKET, Key=key, Body=body,
                                    ContentType="application/json")
                head = self._s3.head_object(Bucket=config.S3_BUCKET, Key=key)
                logger.info("export done", extra={"fields": {
                    "date": day.isoformat(), "key": key, "size": head["ContentLength"]}})
                return {"bucket": config.S3_BUCKET, "key": key,
                        "size": head["ContentLength"], "etag": head["ETag"].strip('"'),
                        "metrics_count": len(payload["metrics"])}
            except ClientError as exc:
                if attempt >= config.WRITE_MAX_ATTEMPTS:
                    logger.error("export gave up", extra={"fields": {"date": day.isoformat(), "error": str(exc)}})
                    raise
                delay = (config.WRITE_BASE_DELAY_MS * (2 ** (attempt - 1))) / 1000.0
                logger.warning("export retry", extra={"fields": {
                    "date": day.isoformat(), "attempt": attempt, "sleep_s": round(delay, 3), "error": str(exc)}})
                time.sleep(delay)
