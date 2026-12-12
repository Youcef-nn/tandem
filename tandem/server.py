"""HTTP + WebSocket entry point."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .room import COLOR_RE, SITE_RE, Peer, ProtocolError, RoomRegistry, _clean_name
from .storage import Storage

STATIC = Path(__file__).parent / "static"
ROOM_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
HELLO_TIMEOUT = 10


def _check_room(room_id: str) -> str:
    if not ROOM_RE.match(room_id):
        raise HTTPException(404, "invalid room id")
    return room_id


def create_app(storage: Storage | None = None) -> FastAPI:
    storage = storage or Storage(os.environ.get("TANDEM_DB", "tandem.db"))
    registry = RoomRegistry(storage)

    app = FastAPI(title="Tandem", version=__version__)
    app.state.registry = registry
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    @app.get("/r/{room_id}", include_in_schema=False)
    async def editor(room_id: str) -> FileResponse:
        _check_room(room_id)
        return FileResponse(STATIC / "editor.html")

    @app.get("/healthz")
    async def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @app.get("/api/rooms/{room_id}/history")
    async def history(room_id: str) -> dict:
        room = await registry.peek(_check_room(room_id))
        return {"room": room.id, "seq": room.seq, "entries": [e.to_json() for e in room.log]}

    @app.get("/api/rooms/{room_id}/text", response_class=PlainTextResponse)
    async def text(room_id: str) -> str:
        room = await registry.peek(_check_room(room_id))
        # the CRDT stores UTF-16 code units; re-pair surrogates before encoding
        return room.doc.text().encode("utf-16", "surrogatepass").decode("utf-16")

    @app.websocket("/ws/{room_id}")
    async def ws_endpoint(ws: WebSocket, room_id: str) -> None:
        if not ROOM_RE.match(room_id):
            await ws.close(code=1008)
            return
        await ws.accept()
        try:
            hello = json.loads(await asyncio.wait_for(ws.receive_text(), HELLO_TIMEOUT))
            site = hello.get("site")
            if hello.get("t") != "hello" or not isinstance(site, str) or not SITE_RE.match(site):
                raise ProtocolError("expected hello")
            color = hello.get("color")
            color = color if isinstance(color, str) and COLOR_RE.match(color) else "#888888"
            last_seq = hello.get("lastSeq")
            last_seq = last_seq if isinstance(last_seq, int) and last_seq >= 0 else 0
            pending = hello.get("pending") or []
        except (TimeoutError, ValueError, AttributeError, WebSocketDisconnect):
            await ws.close(code=1008)
            return

        room = await registry.acquire(room_id)
        peer = Peer(ws, site, _clean_name(hello.get("name")), color)
        try:
            await room.join(peer, last_seq, pending)
            while True:
                await room.handle(peer, json.loads(await ws.receive_text()))
        except WebSocketDisconnect:
            pass
        except (ProtocolError, ValueError) as exc:  # malformed client: drop it
            peer.send({"t": "error", "message": str(exc)})
        finally:
            await room.leave(peer)
            await registry.release(room_id)

    return app


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description="Run the Tandem collaborative editor")
    parser.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    parser.add_argument("--db", default=os.environ.get("TANDEM_DB", "tandem.db"))
    args = parser.parse_args()
    uvicorn.run(create_app(Storage(args.db)), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
