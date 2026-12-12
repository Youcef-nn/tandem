"""Rooms: one shared document, its op log and the peers editing it.

Protocol (JSON over WebSocket)
------------------------------
client -> server
    hello   {site, name, color, lastSeq, pending: [op]}   first message
    ops     {ops: [op]}                                   local edits
    cursor  {anchor: id|null, head: id|null}              selection, as CRDT ids
    rename  {name, color}
    lang    {lang}                                        room syntax mode
server -> client
    init     {seq, snapshot | ops, users, lang}           reply to hello
    ops      {ops, seq, site}                             someone else's edits
    ack      {seq}                                        your edits are durable
    presence {users}
    cursor   {site, anchor, head}
    lang     {lang}

``seq`` is the length of the room's op log. A client remembers the last seq
it has seen; on reconnect it sends that plus its unacknowledged ops, and the
server answers with exactly the ops it missed. Offline edits merge for free
because the CRDT makes re-applying ops harmless.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from dataclasses import dataclass, field
from typing import Any

from fastapi import WebSocket

from .crdt import RGA, Op
from .storage import LogEntry, Storage

SITE_RE = re.compile(r"^[A-Za-z0-9_-]{4,32}$")
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
LANGS = {"python", "javascript", "markdown", "htmlmixed", "css", "clike", "go", "rust", "text"}
MAX_BATCH = 50_000
MAX_COUNTER = 2**53 - 1  # must stay a safe integer in JavaScript
SEND_QUEUE_LIMIT = 2_000
# Public-instance guard rails: keep one room from exhausting a small server.
MAX_ROOM_OPS = 200_000
MAX_PEERS = 25


class ProtocolError(ValueError):
    pass


def _check_id(raw: Any) -> list[Any]:
    if (
        not isinstance(raw, list)
        or len(raw) != 2
        or not isinstance(raw[0], int)
        or isinstance(raw[0], bool)
        or not 0 < raw[0] <= MAX_COUNTER
        or not isinstance(raw[1], str)
        or not SITE_RE.match(raw[1])
    ):
        raise ProtocolError(f"bad id: {raw!r}")
    return [raw[0], raw[1]]


def validate_op(op: Any, sender: str) -> Op:
    """Normalise an incoming op, rejecting anything malformed or spoofed."""
    if not isinstance(op, dict):
        raise ProtocolError("op must be an object")
    kind = op.get("type")
    if kind == "ins":
        nid = _check_id(op.get("id"))
        if nid[1] != sender:
            raise ProtocolError("cannot insert on behalf of another site")
        after = op.get("after")
        ch = op.get("ch")
        if not isinstance(ch, str) or len(ch) != 1:
            raise ProtocolError("ch must be a single character")
        return {
            "type": "ins",
            "id": nid,
            "after": None if after is None else _check_id(after),
            "ch": ch,
        }
    if kind == "del":
        return {"type": "del", "id": _check_id(op.get("id"))}
    raise ProtocolError(f"unknown op type {kind!r}")


@dataclass(eq=False)
class Peer:
    ws: WebSocket
    site: str
    name: str
    color: str
    cursor: dict[str, Any] | None = None
    queue: asyncio.Queue[dict[str, Any] | None] = field(
        default_factory=lambda: asyncio.Queue(SEND_QUEUE_LIMIT)
    )
    writer: asyncio.Task[None] | None = None

    def public(self) -> dict[str, Any]:
        return {"site": self.site, "name": self.name, "color": self.color, "cursor": self.cursor}

    def send(self, msg: dict[str, Any]) -> None:
        """Queue a message without blocking the room.

        Each peer has its own writer task, so one slow connection can't hold
        up a broadcast. A peer that falls too far behind gets disconnected;
        it will reconnect and catch up from its last seq.
        """
        try:
            self.queue.put_nowait(msg)
        except asyncio.QueueFull:
            self.close()

    def close(self) -> None:
        with contextlib.suppress(asyncio.QueueFull):
            self.queue.put_nowait(None)
        if self.queue.full():  # writer is wedged; stop it outright
            if self.writer:
                self.writer.cancel()

    async def run_writer(self) -> None:
        try:
            while (msg := await self.queue.get()) is not None:
                await self.ws.send_json(msg)
        except Exception:  # connection gone; the reader side cleans up
            pass
        finally:
            with contextlib.suppress(Exception):
                await self.ws.close()


class Room:
    def __init__(self, room_id: str, storage: Storage) -> None:
        self.id = room_id
        self.storage = storage
        self.doc = RGA("server")
        self.log: list[LogEntry] = []
        self.peers: dict[str, Peer] = {}
        self.lang = "python"
        self.lock = asyncio.Lock()

    @property
    def seq(self) -> int:
        return len(self.log)

    async def load(self) -> None:
        self.lang, entries = await self.storage.load(self.id)
        for entry in entries:
            self.doc.apply(entry.op)
        self.log = entries

    # -------------------------------------------------------------- lifecycle
    async def join(self, peer: Peer, last_seq: int, pending: list[Any]) -> None:
        async with self.lock:
            if peer.site not in self.peers and len(self.peers) >= MAX_PEERS:
                peer.writer = asyncio.create_task(peer.run_writer())  # to deliver the error
                raise ProtocolError("room is full")
            stale = self.peers.pop(peer.site, None)
            if stale:  # same tab reconnected before we noticed the old socket died
                stale.close()
            self.peers[peer.site] = peer
            peer.writer = asyncio.create_task(peer.run_writer())

            if pending:  # edits made while offline; init's seq acknowledges them
                await self._submit(peer, pending, ack=False)

            init: dict[str, Any] = {"t": "init", "seq": self.seq, "lang": self.lang}
            if 0 < last_seq <= self.seq:
                init["ops"] = [e.op for e in self.log[last_seq:]]
            else:
                init["snapshot"] = self.doc.snapshot()
                init["reset"] = last_seq > self.seq  # server lost history (e.g. :memory: restart)
            init["users"] = [p.public() for p in self.peers.values()]
            peer.send(init)
            self._broadcast_presence()

    async def leave(self, peer: Peer) -> None:
        async with self.lock:
            if self.peers.get(peer.site) is peer:
                del self.peers[peer.site]
                self._broadcast_presence()
        peer.close()

    # ---------------------------------------------------------------- messages
    async def handle(self, peer: Peer, msg: Any) -> None:
        if not isinstance(msg, dict):
            raise ProtocolError("message must be an object")
        kind = msg.get("t")
        if kind == "ops":
            async with self.lock:
                await self._submit(peer, msg.get("ops"))
        elif kind == "cursor":
            anchor, head = msg.get("anchor"), msg.get("head")
            peer.cursor = {
                "anchor": None if anchor is None else _check_id(anchor),
                "head": None if head is None else _check_id(head),
            }
            self._broadcast({"t": "cursor", "site": peer.site, **peer.cursor}, exclude=peer)
        elif kind == "rename":
            peer.name = _clean_name(msg.get("name"))
            if isinstance(msg.get("color"), str) and COLOR_RE.match(msg["color"]):
                peer.color = msg["color"]
            self._broadcast_presence()
        elif kind == "lang":
            lang = msg.get("lang")
            if lang not in LANGS:
                raise ProtocolError(f"unsupported language {lang!r}")
            self.lang = lang
            await self.storage.set_lang(self.id, lang)
            self._broadcast({"t": "lang", "lang": lang})
        else:
            raise ProtocolError(f"unknown message type {kind!r}")

    async def _submit(self, peer: Peer, raw_ops: Any, ack: bool = True) -> None:
        """Apply, persist and fan out a batch of ops. Caller holds the lock."""
        if not isinstance(raw_ops, list) or len(raw_ops) > MAX_BATCH:
            raise ProtocolError("ops must be a list of reasonable size")
        ops = [validate_op(op, peer.site) for op in raw_ops]
        if self.seq + len(ops) > MAX_ROOM_OPS:
            raise ProtocolError("room has reached its size limit")

        applied: list[Op] = []
        for op in ops:
            applied.extend(self.doc.apply(op))
        if applied:
            now = time.time()
            entries = [
                LogEntry(self.seq + i + 1, now, peer.site, op) for i, op in enumerate(applied)
            ]
            await self.storage.append(self.id, entries)
            self.log.extend(entries)
            self._broadcast(
                {"t": "ops", "ops": applied, "seq": self.seq, "site": peer.site}, exclude=peer
            )
        if ack:
            peer.send({"t": "ack", "seq": self.seq})

    # --------------------------------------------------------------- fan-out
    def _broadcast(self, msg: dict[str, Any], exclude: Peer | None = None) -> None:
        for p in list(self.peers.values()):
            if p is not exclude:
                p.send(msg)

    def _broadcast_presence(self) -> None:
        self._broadcast({"t": "presence", "users": [p.public() for p in self.peers.values()]})


def _clean_name(raw: Any) -> str:
    name = str(raw or "").strip()[:32]
    return name or "Anonymous"


class RoomRegistry:
    """Loads rooms on first use and unloads them when the last peer leaves."""

    def __init__(self, storage: Storage) -> None:
        self.storage = storage
        self._rooms: dict[str, Room] = {}
        self._refs: dict[str, int] = {}
        self._lock = asyncio.Lock()

    async def acquire(self, room_id: str) -> Room:
        async with self._lock:
            room = self._rooms.get(room_id)
            if room is None:
                room = Room(room_id, self.storage)
                await room.load()
                self._rooms[room_id] = room
            self._refs[room_id] = self._refs.get(room_id, 0) + 1
            return room

    async def release(self, room_id: str) -> None:
        async with self._lock:
            self._refs[room_id] -= 1
            if self._refs[room_id] <= 0:
                del self._refs[room_id]
                del self._rooms[room_id]

    async def peek(self, room_id: str) -> Room:
        """A read-only view of a room, loaded from storage if nobody is in it."""
        async with self._lock:
            room = self._rooms.get(room_id)
        if room is None:
            room = Room(room_id, self.storage)
            await room.load()
        return room
