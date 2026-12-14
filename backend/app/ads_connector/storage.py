"""Small durable connector record store, shared by every application worker.

Values are canonical JSON. Unique inserts, compare-and-swap updates and atomic
DELETE RETURNING make one-use OAuth credentials and action claims race-safe on
both PostgreSQL and the SQLite used by tests. No credentials are logged.
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any
from weakref import WeakSet

from sqlalchemy import Column, Float, MetaData, String, Table, Text, delete, insert, or_, select, text, update
from sqlalchemy.exc import IntegrityError


metadata = MetaData()
records = Table(
    "ads_connector_records", metadata,
    Column("key", String(512), primary_key=True),
    Column("value", Text, nullable=False),
    Column("expires_at", Float, nullable=True, index=True),
)
_ready: WeakSet = WeakSet()
_schema_lock = threading.Lock()


def _engine():
    from app import db
    return db.engine


def _db():
    engine = _engine()
    if engine not in _ready:
        with _schema_lock:
            if engine not in _ready:
                # checkfirst alone is not race-safe when separate web workers
                # initialize a new PostgreSQL deployment simultaneously.
                if engine.dialect.name == "postgresql":
                    with engine.begin() as conn:
                        conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": 783216945})
                        metadata.create_all(conn)
                else:
                    metadata.create_all(engine)
                _ready.add(engine)
    return engine


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _expiry(ttl: float | None) -> float | None:
    return None if ttl is None else time.time() + max(0, ttl)


def _live():
    return or_(records.c.expires_at.is_(None), records.c.expires_at > time.time())


def get(key: str) -> Any | None:
    with _db().connect() as conn:
        value = conn.execute(select(records.c.value).where(records.c.key == key, _live())).scalar_one_or_none()
    return None if value is None else json.loads(value)


def create(key: str, value: Any, ttl: float | None = None) -> bool:
    engine = _db()
    try:
        with engine.begin() as conn:
            conn.execute(delete(records).where(records.c.key == key, records.c.expires_at <= time.time()))
            conn.execute(insert(records).values(key=key, value=_json(value), expires_at=_expiry(ttl)))
        return True
    except IntegrityError:
        return False


def put(key: str, value: Any, ttl: float | None = None) -> None:
    """Upsert one record. Use create/compare_update for exclusive ownership."""
    engine = _db()
    payload = _json(value)
    expiry = _expiry(ttl)
    with engine.begin() as conn:
        result = conn.execute(update(records).where(records.c.key == key).values(value=payload, expires_at=expiry))
    if result.rowcount:
        return
    try:
        with engine.begin() as conn:
            conn.execute(insert(records).values(key=key, value=payload, expires_at=expiry))
    except IntegrityError:
        with engine.begin() as conn:
            conn.execute(update(records).where(records.c.key == key).values(value=payload, expires_at=expiry))


def take(key: str) -> Any | None:
    with _db().begin() as conn:
        value = conn.execute(delete(records).where(records.c.key == key, _live()).returning(records.c.value)).scalar_one_or_none()
    return None if value is None else json.loads(value)


def compare_update(key: str, expected_value: Any, new_value: Any, ttl: float | None = None) -> bool:
    with _db().begin() as conn:
        result = conn.execute(update(records).where(
            records.c.key == key, records.c.value == _json(expected_value), _live(),
        ).values(value=_json(new_value), expires_at=_expiry(ttl)))
    return bool(result.rowcount)


def delete_if(key: str, expected_value: Any) -> bool:
    """Release a lease only while the caller still owns its exact value."""
    with _db().begin() as conn:
        result = conn.execute(delete(records).where(records.c.key == key, records.c.value == _json(expected_value), _live()))
    return bool(result.rowcount)


def list_prefix(prefix: str, limit: int = 100) -> list[tuple[str, Any]]:
    with _db().connect() as conn:
        rows = conn.execute(select(records.c.key, records.c.value).where(
            records.c.key.startswith(prefix, autoescape=True), _live(),
        ).order_by(records.c.key).limit(max(1, min(int(limit), 10000)))).all()
    return [(key, json.loads(value)) for key, value in rows]


def cleanup_expired(limit: int = 1000) -> int:
    """Bounded housekeeping; never deletes active action or authorization state."""
    with _db().begin() as conn:
        keys = select(records.c.key).where(records.c.expires_at <= time.time()).limit(max(1, min(limit, 10000)))
        result = conn.execute(delete(records).where(records.c.key.in_(keys)))
    return result.rowcount
