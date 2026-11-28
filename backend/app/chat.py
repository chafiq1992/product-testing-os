"""Minimal internal chat / inbox.

A self-contained, WhatsApp-inbox-style direct-messaging system for the app's own
accounts. Customer conversations are restricted to their linked merchants.
It does NOT use the WhatsApp API.

Features
--------
- Account directory + search-by-handle (Telegram/WhatsApp style).
- 1:1 conversations with text, image, video, audio and generic file messages.
- Realtime over WebSocket (delivery + read receipts + presence + typing).
- Separate "chat-media" blob store (mirrors the upload-blob cross-instance fallback).

Everything lives behind ``/api/chat`` and ``/chat-media`` and is mounted from main.py
via ``app.include_router(chat.router)``.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import mimetypes
import re
from collections import defaultdict
from datetime import datetime
from typing import Any, Dict, List, Optional, Set
from uuid import uuid4

from fastapi import APIRouter, File, Form, HTTPException, Request, Response, UploadFile, WebSocket, WebSocketDisconnect
from pydantic import BaseModel
from sqlalchemy import Column, DateTime, Index, String, Text, desc, or_

from app import db
from app.sendo_wholesale_chat import CHAT_ID_PREFIX, catalog as sendo_catalog, read_chat_identity, register_chat_profile

log = logging.getLogger("app.chat")

# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


class ChatAccount(db.Base):
    """A participant that can send/receive messages (vendor, agent, customer...)."""

    __tablename__ = "chat_accounts"

    id = Column(String, primary_key=True)           # canonical id / handle (lowercased)
    handle = Column(String, nullable=False)          # searchable handle (lowercased)
    display_name = Column(String, nullable=True)
    avatar_url = Column(String, nullable=True)
    kind = Column(String, nullable=True)             # 'vendor' | 'agent' | 'customer'
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    last_seen = Column(DateTime, nullable=True)


Index("ix_chat_accounts_handle", ChatAccount.handle)


class ChatMessage(db.Base):
    __tablename__ = "chat_messages"

    id = Column(String, primary_key=True)            # uuid
    conversation_id = Column(String, nullable=False, index=True)  # sorted "a|b"
    sender_id = Column(String, nullable=False, index=True)
    recipient_id = Column(String, nullable=False, index=True)
    msg_type = Column(String, nullable=False, default="text")     # text|image|video|audio|file|product|catalog
    text = Column(Text, nullable=True)
    media_url = Column(String, nullable=True)
    media_mime = Column(String, nullable=True)
    media_name = Column(String, nullable=True)
    duration = Column(String, nullable=True)         # audio length (seconds, as string)
    data_json = Column(Text, nullable=True)          # structured payload for product/catalog cards
    status = Column(String, nullable=False, default="sent")       # sent|delivered|read
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)
    read_at = Column(DateTime, nullable=True)


Index("ix_chat_messages_conv_created", ChatMessage.conversation_id, ChatMessage.created_at)

db.Base.metadata.create_all(db.engine)


def _ensure_chat_columns() -> None:
    """Add columns introduced after a table was first created (no Alembic here)."""
    from sqlalchemy import text as _sa_text
    for table, col, ddl in [("chat_messages", "data_json", "ALTER TABLE chat_messages ADD COLUMN data_json TEXT")]:
        try:
            with db.engine.begin() as conn:
                conn.execute(_sa_text(ddl))
        except Exception:
            pass  # column already exists


_ensure_chat_columns()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

MEDIA_TYPES = {"image", "video", "audio", "file"}
CARD_TYPES = {"product", "catalog"}
ALLOWED_TYPES = {"text"} | MEDIA_TYPES | CARD_TYPES


def _norm_id(value: Any) -> str:
    return str(value or "").strip().lower()


def _private_account(account_id: str) -> bool:
    return account_id.startswith(("customer:", CHAT_ID_PREFIX))


def _peer_allowed(actor: str, peer: str) -> bool:
    actor, peer = _norm_id(actor), _norm_id(peer)
    if not actor or not peer:
        return False
    if actor == peer:
        return True
    try:
        from app.customer_accounts import chat_peer_allowed
        return bool(chat_peer_allowed(actor, peer))
    except ImportError:
        return not _private_account(actor) and not _private_account(peer)
    except Exception:
        # New customer data stays closed if its relationship store is unavailable.
        log.exception("chat relationship lookup failed")
        return not _private_account(actor) and not _private_account(peer)


def _actor(request: Request | None, fallback: str = "") -> str:
    if request is None:
        return _norm_id(fallback)  # Internal calls have no HTTP identity surface.
    state = request.scope.get("state") or {}
    if state.get("chat_operator"):
        return _norm_id(fallback)
    return _norm_id(state.get("chat_actor") or fallback)


def _ensure_peer(request: Request | None, actor: str, peer: str) -> None:
    if request is not None and (request.scope.get("state") or {}).get("chat_operator"):
        return
    if not _peer_allowed(actor, peer):
        raise HTTPException(403, "Conversation is not available")


def _linked_directory(actor: str, term: str = "") -> list[dict]:
    try:
        from app.customer_accounts import directory_for
        return directory_for(actor, term)
    except ImportError:
        return []
    except Exception:
        log.exception("chat linked directory lookup failed")
        return []


def conversation_id(a: str, b: str) -> str:
    x, y = _norm_id(a), _norm_id(b)
    return "|".join(sorted([x, y]))


def _iso(dt: Optional[datetime]) -> Optional[str]:
    if not dt:
        return None
    return dt.replace(microsecond=0).isoformat() + "Z"


def _account_dict(acc: ChatAccount) -> Dict[str, Any]:
    return {
        "id": acc.id,
        "handle": acc.handle,
        "name": acc.display_name or acc.handle or acc.id,
        "avatar": acc.avatar_url or "",
        "kind": acc.kind or "",
        "online": manager.is_online(acc.id),
        "last_seen": _iso(acc.last_seen),
    }


def _message_dict(m: ChatMessage) -> Dict[str, Any]:
    return {
        "id": m.id,
        "conversation_id": m.conversation_id,
        "sender_id": m.sender_id,
        "recipient_id": m.recipient_id,
        "type": m.msg_type,
        "text": m.text,
        "media_url": m.media_url,
        "media_mime": m.media_mime,
        "media_name": m.media_name,
        "duration": m.duration,
        "card": (json.loads(m.data_json) if m.data_json else None),
        "status": m.status,
        "created_at": _iso(m.created_at),
        "read_at": _iso(m.read_at),
    }


def upsert_account(
    account_id: str,
    *,
    handle: str | None = None,
    name: str | None = None,
    avatar: str | None = None,
    kind: str | None = None,
    touch: bool = False,
) -> Dict[str, Any]:
    aid = _norm_id(account_id)
    if not aid:
        raise ValueError("account id required")
    with db.SessionLocal() as session:
        acc = session.get(ChatAccount, aid)
        if not acc:
            acc = ChatAccount(id=aid, handle=_norm_id(handle) or aid, created_at=datetime.utcnow())
            session.add(acc)
        if handle:
            acc.handle = _norm_id(handle)
        if name is not None:
            acc.display_name = name
        if avatar is not None:
            acc.avatar_url = avatar
        if kind is not None:
            acc.kind = kind
        if touch:
            acc.last_seen = datetime.utcnow()
        session.commit()
        return _account_dict(acc)


def get_account(account_id: str) -> Optional[Dict[str, Any]]:
    with db.SessionLocal() as session:
        acc = session.get(ChatAccount, _norm_id(account_id))
        return _account_dict(acc) if acc else None


# ---------------------------------------------------------------------------
# WebSocket connection manager
# ---------------------------------------------------------------------------


async def _ensure_native_socket(websocket: WebSocket) -> bool:
    identity = (websocket.scope.get("state") or {}).get("sendo_chat")
    if identity is None:
        return True
    try:
        if (await read_chat_identity(dict(websocket.headers))).chat_id == identity.chat_id:
            return True
    except HTTPException:
        pass
    await websocket.close(code=4401)
    return False


class ConnectionManager:
    def __init__(self) -> None:
        self.connections: Dict[str, Set[WebSocket]] = defaultdict(set)
        self._lock = asyncio.Lock()

    def is_online(self, account_id: str) -> bool:
        return bool(self.connections.get(_norm_id(account_id)))

    def online_ids(self) -> List[str]:
        return [aid for aid, conns in self.connections.items() if conns]

    async def connect(self, ws: WebSocket, account_id: str) -> None:
        await ws.accept()
        aid = _norm_id(account_id)
        async with self._lock:
            self.connections[aid].add(ws)

    def disconnect(self, ws: WebSocket, account_id: str) -> None:
        aid = _norm_id(account_id)
        conns = self.connections.get(aid)
        if conns:
            conns.discard(ws)
            if not conns:
                self.connections.pop(aid, None)

    async def send_to(self, account_id: str, payload: dict) -> bool:
        """Send a JSON payload to all live sockets of an account. Returns True if delivered."""
        aid = _norm_id(account_id)
        data = (payload or {}).get("data") or {}
        event = (payload or {}).get("type")
        if event == "presence" and not _peer_allowed(aid, data.get("id")):
            return False
        if event == "presence_snapshot":
            payload = {**payload, "data": {**data, "online": [p for p in data.get("online", []) if _peer_allowed(aid, p)]}}
        if event == "message":
            peer = data.get("recipient_id") if data.get("sender_id") == aid else data.get("sender_id")
            if not _peer_allowed(aid, peer):
                return False
        if event in {"typing", "read"} and not _peer_allowed(aid, data.get("peer")):
            return False
        conns = list(self.connections.get(aid) or [])
        delivered = False
        for ws in conns:
            try:
                if event in {"message", "read", "typing"} and not await _ensure_native_socket(ws):
                    self.disconnect(ws, aid)
                    continue
                await ws.send_json(payload)
                delivered = True
            except Exception:
                self.disconnect(ws, aid)
        return delivered

    async def send_to_all(self, payload: dict) -> None:
        for aid in list(self.connections.keys()):
            await self.send_to(aid, payload)


manager = ConnectionManager()


# ---------------------------------------------------------------------------
# Cross-instance delivery (Redis pub/sub; degrades to local-only delivery)
# ---------------------------------------------------------------------------
# Cloud Run runs multiple instances, and each holds its own in-memory set of
# WebSocket connections. Without a shared bus, a message sent on instance A is
# never pushed to a peer connected on instance B — it only appears on reload.
# We fan out every realtime event through Redis so all instances deliver to
# their local sockets. If Redis is unreachable we silently fall back to
# local-only delivery (same-instance still works; clients poll as a backstop).

import os as _os

try:
    import redis.asyncio as _aioredis  # type: ignore
except Exception:  # pragma: no cover
    _aioredis = None  # type: ignore

try:
    from app.config import CELERY_BROKER_URL as _DEFAULT_REDIS_URL
except Exception:
    _DEFAULT_REDIS_URL = ""

INSTANCE_ID = uuid4().hex[:10]
_CHAT_CHANNEL = "chat_events_v1"
_redis = None
_redis_ready = False
_pubsub_task = None
_pubsub_lock = asyncio.Lock()
_pubsub_next_attempt = 0.0


def _chat_redis_url() -> str:
    return (_os.getenv("CHAT_REDIS_URL") or _os.getenv("CELERY_BROKER_URL") or _DEFAULT_REDIS_URL or "").strip()


async def ensure_pubsub() -> None:
    """Connect to Redis and start the subscriber loop (idempotent, best-effort).

    Never blocks a caller for long: when Redis is unreachable it backs off so
    repeated connection attempts don't add latency to every WebSocket connect.
    """
    global _redis, _redis_ready, _pubsub_task, _pubsub_next_attempt
    if _redis_ready or _aioredis is None:
        return
    import time as _t
    if _t.monotonic() < _pubsub_next_attempt:
        return
    async with _pubsub_lock:
        if _redis_ready or _t.monotonic() < _pubsub_next_attempt:
            return
        url = _chat_redis_url()
        if not url:
            _pubsub_next_attempt = _t.monotonic() + 600
            return
        try:
            client = _aioredis.from_url(
                url, encoding="utf-8", decode_responses=True,
                socket_connect_timeout=3, socket_timeout=5, health_check_interval=30,
            )
            await client.ping()
            _redis = client
            _pubsub_task = asyncio.create_task(_subscribe_loop())
            _redis_ready = True
            log.info("chat pubsub connected (instance=%s)", INSTANCE_ID)
        except Exception as e:
            log.warning("chat pubsub unavailable; local-only delivery: %s", e)
            _redis = None
            _redis_ready = False
            _pubsub_next_attempt = _t.monotonic() + 30  # back off; retry later


async def _subscribe_loop() -> None:
    while _redis is not None:
        try:
            pubsub = _redis.pubsub()
            await pubsub.subscribe(_CHAT_CHANNEL)
            while _redis is not None:
                # get_message(timeout=...) returns None when the channel is
                # merely idle. pubsub.listen() instead blocks on a raw socket
                # read, which the client's socket_timeout (5s, set above) turns
                # into "Timeout reading from <host>" on every quiet interval.
                # The handler below then tears the subscription down and rebuilds
                # it, so `PUBSUB NUMSUB chat_events_v1` reads 0 most of the time
                # and anything published during a gap never reaches the other
                # workers. Verified on the Netcup box: with listen(), NUMSUB was
                # 0 while a WebSocket was connected.
                msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                if msg is None:
                    continue
                if msg.get("type") != "message":
                    continue
                try:
                    env = json.loads(msg["data"])
                except Exception:
                    continue
                if env.get("origin") == INSTANCE_ID:
                    continue  # the origin instance already delivered locally
                payload = env.get("payload")
                targets = env.get("targets") or []
                if "*" in targets:
                    await manager.send_to_all(payload)
                else:
                    for t in targets:
                        await manager.send_to(t, payload)
        except asyncio.CancelledError:
            break
        except Exception as e:
            log.warning("chat pubsub loop error (retrying): %s", e)
            await asyncio.sleep(2)


async def _publish(targets: List[str], payload: dict) -> None:
    if not _redis_ready or _redis is None:
        return
    try:
        await _redis.publish(_CHAT_CHANNEL, json.dumps({"origin": INSTANCE_ID, "targets": targets, "payload": payload}))
    except Exception as e:
        log.warning("chat publish failed: %s", e)


async def _fanout(targets: List[str], payload: dict) -> None:
    """Deliver to local sockets immediately + publish for other instances."""
    uniq = list({_norm_id(t) for t in targets if t})
    for t in uniq:
        await manager.send_to(t, payload)
    await _publish(uniq, payload)


async def _fanout_all(payload: dict) -> None:
    await manager.send_to_all(payload)
    await _publish(["*"], payload)


async def _broadcast_presence(account_id: str, online: bool) -> None:
    await _fanout_all({"type": "presence", "data": {"id": _norm_id(account_id), "online": online}})


# ---------------------------------------------------------------------------
# Directory providers
# ---------------------------------------------------------------------------
# Other modules (e.g. the wholesale vendor registry, a future customer dashboard)
# can expose their accounts to chat search without this module knowing about them.
# A provider is ``fn(term: str) -> list[dict]`` returning account dicts that look
# like {"id", "handle", "name", "avatar", "kind"}.
_directory_providers: List[Any] = []


def register_directory_provider(fn) -> None:
    if fn not in _directory_providers:
        _directory_providers.append(fn)


def _provider_accounts(term: str) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for fn in _directory_providers:
        try:
            for acc in fn(term) or []:
                aid = _norm_id(acc.get("id") or acc.get("handle"))
                if not aid:
                    continue
                out.append({
                    "id": aid,
                    "handle": _norm_id(acc.get("handle") or aid),
                    "name": acc.get("name") or acc.get("handle") or aid,
                    "avatar": acc.get("avatar") or "",
                    "kind": acc.get("kind") or "",
                    "catalog_vendor_id": acc.get("catalog_vendor_id") or None,
                    "online": manager.is_online(aid),
                    "last_seen": None,
                })
        except Exception as e:
            log.warning("chat directory provider failed: %s", e)
    return out


# ---------------------------------------------------------------------------
# Core: persist + deliver a message
# ---------------------------------------------------------------------------


async def persist_and_deliver(
    *,
    sender: str,
    recipient: str,
    msg_type: str = "text",
    text: str | None = None,
    media_url: str | None = None,
    media_mime: str | None = None,
    media_name: str | None = None,
    duration: str | None = None,
    card: dict | None = None,
    client_id: str | None = None,
) -> Dict[str, Any]:
    sender_id = _norm_id(sender)
    recipient_id = _norm_id(recipient)
    if not sender_id or not recipient_id:
        raise ValueError("sender and recipient required")
    mtype = (msg_type or "text").strip().lower()
    if mtype not in ALLOWED_TYPES:
        mtype = "text"
    if mtype == "text" and not (text or "").strip():
        raise ValueError("empty message")
    if mtype in MEDIA_TYPES and not media_url:
        raise ValueError("media_url required")
    if mtype in CARD_TYPES and not card:
        raise ValueError("card payload required")

    # Ensure both accounts exist (so a fresh DM target shows up in directories).
    upsert_account(sender_id, touch=True)
    upsert_account(recipient_id)

    recipient_online = manager.is_online(recipient_id)
    msg = ChatMessage(
        id=str(uuid4()),
        conversation_id=conversation_id(sender_id, recipient_id),
        sender_id=sender_id,
        recipient_id=recipient_id,
        msg_type=mtype,
        text=text,
        media_url=media_url,
        media_mime=media_mime,
        media_name=media_name,
        duration=duration,
        data_json=(json.dumps(card, ensure_ascii=False) if card else None),
        status="delivered" if recipient_online else "sent",
        created_at=datetime.utcnow(),
    )
    with db.SessionLocal() as session:
        session.add(msg)
        session.commit()
        payload = _message_dict(msg)

    if client_id:
        payload["client_id"] = client_id

    event = {"type": "message", "data": payload}
    # Deliver to recipient + echo to sender's other tabs (across all instances).
    await _fanout([recipient_id, sender_id], event)
    return payload


async def mark_read(me: str, peer: str) -> int:
    me_id, peer_id = _norm_id(me), _norm_id(peer)
    now = datetime.utcnow()
    ids: List[str] = []
    with db.SessionLocal() as session:
        rows = (
            session.query(ChatMessage)
            .filter(
                ChatMessage.recipient_id == me_id,
                ChatMessage.sender_id == peer_id,
                ChatMessage.status != "read",
            )
            .all()
        )
        for r in rows:
            r.status = "read"
            r.read_at = now
            ids.append(r.id)
        if ids:
            session.commit()
    if ids:
        await _fanout(
            [peer_id],
            {"type": "read", "data": {"peer": me_id, "message_ids": ids, "read_at": _iso(now)}},
        )
    return len(ids)


# ---------------------------------------------------------------------------
# Separate chat-media store (mirrors the upload-blob cross-instance fallback)
# ---------------------------------------------------------------------------


def _media_blob_key(filename: str) -> str:
    return f"chat_media:{filename}"


def _persist_media_blob(filename: str, data: bytes, content_type: str | None, owner: str = "") -> None:
    try:
        db.set_app_setting(
            None,
            _media_blob_key(filename),
            {
                "filename": filename,
                "content_type": content_type or mimetypes.guess_type(filename)[0] or "application/octet-stream",
                "data_b64": base64.b64encode(data).decode("ascii"),
                "owner": _norm_id(owner),
                "created_at": datetime.utcnow().isoformat() + "Z",
            },
        )
    except Exception as e:
        log.warning("Failed to persist chat media blob %s: %s", filename, e)


def _load_media_blob(filename: str):
    try:
        payload = db.get_app_setting(None, _media_blob_key(filename))
        if not isinstance(payload, dict):
            return None
        raw = base64.b64decode(str(payload.get("data_b64") or ""))
        if not raw:
            return None
        ct = str(payload.get("content_type") or mimetypes.guess_type(filename)[0] or "application/octet-stream")
        return raw, ct
    except Exception:
        return None


def _may_attach_media(actor: str, media_url: str | None) -> bool:
    # A guessed private upload URL cannot be laundered into a new conversation.
    if not media_url or not media_url.startswith("/chat-media/"):
        return True
    metadata = db.get_app_setting(None, _media_blob_key(media_url.rsplit("/", 1)[-1])) or {}
    owner = _norm_id(metadata.get("owner"))
    if actor == owner:
        return True
    if not _private_account(actor) and not _private_account(owner):
        return True  # Existing merchant attachment behavior.
    with db.SessionLocal() as session:
        rows = session.query(ChatMessage).filter(ChatMessage.media_url == media_url).all()
    return any(actor in {m.sender_id, m.recipient_id} and _peer_allowed(actor,
        m.recipient_id if actor == m.sender_id else m.sender_id) for m in rows)


# ---------------------------------------------------------------------------
# Router
# ---------------------------------------------------------------------------

router = APIRouter()


class RegisterReq(BaseModel):
    id: str
    handle: Optional[str] = None
    name: Optional[str] = None
    avatar: Optional[str] = None
    kind: Optional[str] = None


class SendReq(BaseModel):
    sender: str
    recipient: str
    type: Optional[str] = "text"
    text: Optional[str] = None
    media_url: Optional[str] = None
    media_mime: Optional[str] = None
    media_name: Optional[str] = None
    duration: Optional[str] = None
    card: Optional[Dict[str, Any]] = None
    client_id: Optional[str] = None


class ReadReq(BaseModel):
    me: str
    peer: str


@router.post("/api/chat/register")
async def chat_register(req: RegisterReq, request: Request = None):
    try:
        actor = _actor(request, req.id)
        native = (request.scope.get("state") or {}).get("sendo_chat") if request else None
        if native is not None:
            return {"data": register_chat_profile(native)}
        kind = "customer" if actor.startswith("customer:") else "seller" if actor.startswith("seller:") else req.kind
        acc = upsert_account(
            req.id, handle=req.handle or req.id, name=req.name, avatar=req.avatar, kind=kind, touch=True
        )
        return {"data": acc}
    except Exception as e:
        return {"error": str(e)}


@router.get("/api/chat/search")
async def chat_search(q: str = "", me: str = "", limit: int = 20, request: Request = None):
    term = _norm_id(q).lstrip("@")
    me_id = _actor(request, me)
    cap = max(1, min(limit, 50))

    merged: Dict[str, Dict[str, Any]] = {}
    directory = _provider_accounts("") + _linked_directory(me_id, term)
    vendor_ids_by_handle = {a["handle"]: a["id"] for a in directory if a.get("kind") == "vendor"}
    # 1) Registered chat accounts (authoritative — keep real avatar/presence).
    with db.SessionLocal() as session:
        query = session.query(ChatAccount)
        if term:
            like = f"%{term}%"
            query = query.filter(or_(ChatAccount.handle.like(like), ChatAccount.display_name.ilike(like)))
        rows = query.order_by(ChatAccount.handle).limit(cap * 2).all()
    for a in rows:
        canonical_id = vendor_ids_by_handle.get(_norm_id(a.handle))
        if canonical_id and canonical_id != a.id and (a.kind == "vendor" or a.id == a.handle):
            # Keep old messages, but never advertise a retired username alias
            # as the current account's inbox.
            continue
        if a.id != me_id:
            merged[a.id] = _account_dict(a)

    # 2) Accounts known to other modules (vendors, customers...) not yet registered.
    for acc in directory:
        if term and term not in _norm_id(acc.get("handle")) and term not in str(acc.get("name") or "").lower():
            continue
        if acc["id"] != me_id:
            if acc["id"] not in merged:
                merged[acc["id"]] = acc
            elif acc.get("catalog_vendor_id"):
                merged[acc["id"]]["catalog_vendor_id"] = acc["catalog_vendor_id"]

    out = sorted((a for a in merged.values() if _peer_allowed(me_id, a["id"])), key=lambda a: a.get("handle") or "")
    return {"data": out[:cap]}


@router.get("/api/chat/account/{account_id}")
async def chat_account(account_id: str, request: Request = None):
    actor = _actor(request, account_id)
    _ensure_peer(request, actor, account_id)
    acc = get_account(account_id)
    if not acc:
        acc = next((a for a in _linked_directory(actor) if a["id"] == _norm_id(account_id)), None)
        if not acc:
            return {"error": "not_found"}
    for known in _provider_accounts("") + _linked_directory(actor):
        if known["id"] == acc["id"] and known.get("catalog_vendor_id"):
            acc["catalog_vendor_id"] = known["catalog_vendor_id"]
            break
    return {"data": acc}


@router.get("/api/chat/conversations")
async def chat_conversations(me: str, limit: int = 100, request: Request = None):
    me_id = _actor(request, me)
    if not me_id:
        return {"error": "me required"}
    with db.SessionLocal() as session:
        rows = (
            session.query(ChatMessage)
            .filter(or_(ChatMessage.sender_id == me_id, ChatMessage.recipient_id == me_id))
            .order_by(desc(ChatMessage.created_at))
            .limit(2000)
            .all()
        )
        convos: Dict[str, Dict[str, Any]] = {}
        allowed_peers: Dict[str, bool] = {}
        for m in rows:
            peer_id = m.recipient_id if m.sender_id == me_id else m.sender_id
            if peer_id not in allowed_peers:
                allowed_peers[peer_id] = _peer_allowed(me_id, peer_id)
            if not allowed_peers[peer_id]:
                continue
            entry = convos.get(peer_id)
            if entry is None:
                entry = {"peer_id": peer_id, "last_message": _message_dict(m), "unread": 0}
                convos[peer_id] = entry
            # rows are newest-first, so the first one seen is the last_message
            if m.recipient_id == me_id and m.status != "read":
                entry["unread"] += 1
        peer_ids = list(convos.keys())
        accounts = {a.id: a for a in session.query(ChatAccount).filter(ChatAccount.id.in_(peer_ids)).all()} if peer_ids else {}

    result = []
    linked = {a["id"]: a for a in _linked_directory(me_id)}
    directory = {a["id"]: a for a in _provider_accounts("")}
    directory.update(linked)
    for peer_id, entry in convos.items():
        acc = accounts.get(peer_id)
        peer = _account_dict(acc) if acc else {
            "id": peer_id, "handle": peer_id, "name": peer_id, "avatar": "", "kind": "",
            "online": manager.is_online(peer_id), "last_seen": None,
        }
        known = directory.get(peer_id, {})
        if peer_id in linked or not acc or (peer["name"] == peer_id and peer["handle"] == peer_id):
            for field in ("name", "handle", "avatar", "kind"):
                if field in known:
                    peer[field] = known[field]
        if known.get("catalog_vendor_id"):
            peer["catalog_vendor_id"] = known["catalog_vendor_id"]
        result.append({"peer": peer, "last_message": entry["last_message"], "unread": entry["unread"]})
    result.sort(key=lambda r: (r["last_message"] or {}).get("created_at") or "", reverse=True)
    return {"data": result[: max(1, min(limit, 200))]}


@router.get("/api/chat/messages")
async def chat_messages(me: str, peer: str, before: str | None = None, after: str | None = None, limit: int = 40, request: Request = None):
    _ensure_peer(request, _actor(request, me), peer)
    cid = conversation_id(me, peer)
    with db.SessionLocal() as session:
        query = session.query(ChatMessage).filter(ChatMessage.conversation_id == cid)
        # Incremental poll: only messages newer than `after` (cheap, indexed), asc.
        if after:
            try:
                adt = datetime.fromisoformat(after.replace("Z", ""))
                rows = (
                    query.filter(ChatMessage.created_at > adt)
                    .order_by(ChatMessage.created_at)
                    .limit(200)
                    .all()
                )
                return {"data": [_message_dict(m) for m in rows]}
            except Exception:
                pass
        if before:
            try:
                bdt = datetime.fromisoformat(before.replace("Z", ""))
                query = query.filter(ChatMessage.created_at < bdt)
            except Exception:
                pass
        rows = query.order_by(desc(ChatMessage.created_at)).limit(max(1, min(limit, 100))).all()
    rows.reverse()  # chronological asc
    return {"data": [_message_dict(m) for m in rows]}


@router.post("/api/chat/send")
async def chat_send(req: SendReq, request: Request = None):
    actor = _actor(request, req.sender)
    _ensure_peer(request, actor, req.recipient)
    if not _may_attach_media(actor, req.media_url):
        raise HTTPException(403, "Attachment is not available")
    try:
        msg = await persist_and_deliver(
            sender=req.sender,
            recipient=req.recipient,
            msg_type=req.type or "text",
            text=req.text,
            media_url=req.media_url,
            media_mime=req.media_mime,
            media_name=req.media_name,
            duration=req.duration,
            card=req.card,
            client_id=req.client_id,
        )
        return {"data": msg}
    except ValueError as e:
        return {"error": str(e)}
    except Exception as e:
        log.exception("chat_send failed")
        return {"error": str(e)}


@router.post("/api/chat/read")
async def chat_read(req: ReadReq, request: Request = None):
    _ensure_peer(request, _actor(request, req.me), req.peer)
    n = await mark_read(req.me, req.peer)
    return {"data": {"updated": n}}


@router.post("/api/chat/upload")
async def chat_upload(request: Request, file: UploadFile = File(...), kind: str = Form("file")):
    try:
        data = await file.read()
        if not data:
            return {"error": "empty file"}
        safe_name = (file.filename or "media").replace("/", "_").replace("\\", "_")
        path_name = re.sub(r"[^A-Za-z0-9_.-]", "_", safe_name)[:180]
        filename = f"chat_{uuid4().hex}_{path_name}"
        content_type = file.content_type or mimetypes.guess_type(filename)[0] or "application/octet-stream"
        _persist_media_blob(filename, data, content_type, _actor(request))
        return {
            "data": {
                "url": f"/chat-media/{filename}",
                "filename": filename,
                "mime": content_type,
                "name": safe_name,
                "size": len(data),
            }
        }
    except Exception as e:
        log.exception("chat_upload failed")
        return {"error": str(e)}


def _native_catalog_identity(request: Request, vendor: str):
    identity = (request.scope.get("state") or {}).get("sendo_chat")
    if identity is None or _norm_id(vendor) != identity.chat_id:
        raise HTTPException(403, "Catalog is not available")
    return identity


@router.get("/api/chat/sendo/catalog")
async def chat_sendo_catalog(request: Request, vendor: str):
    return {"data": await sendo_catalog(_native_catalog_identity(request, vendor))}


@router.get("/api/chat/sendo/catalog/product")
async def chat_sendo_catalog_product(request: Request, vendor: str, id: str):
    product = await sendo_catalog(_native_catalog_identity(request, vendor), id)
    if product is None:
        raise HTTPException(404, "Product is not available")
    return {"data": product}


@router.api_route("/chat-media/{filename:path}", methods=["GET", "HEAD"])
async def chat_media_file(filename: str, request: Request):
    safe_name = (filename or "").replace("\\", "/").split("/")[-1]
    if not safe_name or safe_name in {".", ".."}:
        return Response(status_code=404)
    blob = _load_media_blob(safe_name)
    if not blob:
        return Response(status_code=404)
    state = request.scope.get("state") or {}
    actors = state.get("chat_actors") or [_actor(request)]
    metadata = db.get_app_setting(None, _media_blob_key(safe_name)) or {}
    owner = _norm_id(metadata.get("owner"))
    if not state.get("chat_operator"):
        allowed = any(actor and actor == owner for actor in actors)
        if not allowed:
            with db.SessionLocal() as session:
                rows = session.query(ChatMessage).filter(ChatMessage.media_url == "/chat-media/" + safe_name).all()
            allowed = any(actor in {m.sender_id, m.recipient_id} and _peer_allowed(actor, m.recipient_id if actor == m.sender_id else m.sender_id) for actor in actors for m in rows)
        if not allowed and (_private_account(owner) or any(_private_account(a) for a in actors)):
            return Response(status_code=403)
    data, content_type = blob
    body = b"" if request.method == "HEAD" else data
    headers = {"Cache-Control": "private, no-store"}
    if owner.startswith(CHAT_ID_PREFIX) or any(actor.startswith(CHAT_ID_PREFIX) for actor in actors):
        headers.update({"Content-Security-Policy": "sandbox", "X-Content-Type-Options": "nosniff"})
    return Response(content=body, media_type=content_type, headers=headers)


@router.websocket("/api/chat/ws/{account_id}")
async def chat_ws(websocket: WebSocket, account_id: str):
    aid = _norm_id(account_id)
    if not aid:
        await websocket.close(code=4400)
        return
    asyncio.create_task(ensure_pubsub())  # connect the cross-instance bus in the background
    was_online = manager.is_online(aid)
    await manager.connect(websocket, aid)
    upsert_account(aid, touch=True)
    if not was_online:
        await _broadcast_presence(aid, True)
    # Tell the freshly-connected client who is currently online.
    try:
        await websocket.send_json({"type": "presence_snapshot", "data": {"online": [peer for peer in manager.online_ids() if _peer_allowed(aid, peer)]}})
    except Exception:
        pass

    idle_timeout = 150.0
    try:
        while True:
            try:
                data = await asyncio.wait_for(websocket.receive_json(), timeout=idle_timeout)
            except asyncio.TimeoutError:
                await websocket.close(code=1001)
                break
            except (WebSocketDisconnect, RuntimeError):
                break

            mtype = data.get("type")
            payload = data.get("data") or {}
            if not await _ensure_native_socket(websocket):
                break
            if aid.startswith(("customer:", "seller:")) and not (websocket.scope.get("state") or {}).get("chat_operator"):
                from app.auth_gate import resolve_principals
                principals = resolve_principals(dict(websocket.headers))
                principal = principals.get("customer" if aid.startswith("customer:") else "seller_chat")
                if not principal or principal.get("chat_id") != aid:
                    await websocket.close(code=4401)
                    break

            if mtype == "ping":
                try:
                    await websocket.send_json({"type": "pong"})
                except Exception:
                    break
            elif mtype == "send_message":
                try:
                    if not _peer_allowed(aid, payload.get("recipient") or payload.get("peer")):
                        raise ValueError("Conversation is not available")
                    if not _may_attach_media(aid, payload.get("media_url")):
                        raise ValueError("Attachment is not available")
                    await persist_and_deliver(
                        sender=aid,
                        recipient=payload.get("recipient") or payload.get("peer"),
                        msg_type=payload.get("type") or "text",
                        text=payload.get("text"),
                        media_url=payload.get("media_url"),
                        media_mime=payload.get("media_mime"),
                        media_name=payload.get("media_name"),
                        duration=payload.get("duration"),
                        card=payload.get("card"),
                        client_id=payload.get("client_id"),
                    )
                except Exception as e:
                    try:
                        await websocket.send_json({"type": "error", "data": {"message": str(e), "client_id": payload.get("client_id")}})
                    except Exception:
                        break
            elif mtype == "read":
                if _peer_allowed(aid, payload.get("peer")):
                    await mark_read(aid, payload.get("peer") or "")
                else:
                    await websocket.send_json({"type": "error", "data": {"message": "Conversation is not available"}})
            elif mtype == "typing":
                peer = _norm_id(payload.get("peer"))
                if peer and _peer_allowed(aid, peer):
                    await _fanout([peer], {"type": "typing", "data": {"peer": aid, "typing": bool(payload.get("typing", True))}})
    except WebSocketDisconnect:
        pass
    except Exception as e:
        log.warning("chat_ws error for %s: %s", aid, e)
    finally:
        manager.disconnect(websocket, aid)
        upsert_account(aid, touch=True)
        if not manager.is_online(aid):
            try:
                await _broadcast_presence(aid, False)
            except Exception:
                pass
