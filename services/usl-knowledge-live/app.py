"""USL Knowledge live service: shared canvases over WebSocket, files in Git.

Odoo decides who may open a canvas and signs a short-lived pass. This service
only checks the pass; it holds no account and no business data.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
from pathlib import Path, PurePosixPath

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.responses import JSONResponse, Response
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocketDisconnect

import canvas_doc
from rooms import IMAGE_TYPES, Client, Store, write_atomic

_logger = logging.getLogger("usl.knowledge.live")
SECRET = os.environ["USL_KNOWLEDGE_LIVE_SECRET"].encode()
ORIGINS = [origin for origin in os.environ.get("USL_KNOWLEDGE_ALLOWED_ORIGINS", "").split(",") if origin]
PROTOCOL = "usl-knowledge"
IMAGE_LIMIT = 20 * 1024 * 1024


def _signature(payload: bytes) -> str:
    return base64.urlsafe_b64encode(hmac.new(SECRET, payload, hashlib.sha256).digest()).rstrip(b"=").decode()


def read_pass(token: str) -> dict:
    payload, _, signature = token.partition(".")
    if not hmac.compare_digest(_signature(payload.encode()), signature):
        raise PermissionError("Invalid pass")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    if claims.get("aud") != "canvas" or claims["exp"] <= time.time():
        raise PermissionError("Expired pass")
    return claims


def _bearer(request) -> dict:
    return read_pass(request.headers.get("authorization", "").removeprefix("Bearer "))


async def live(websocket) -> None:
    offered = websocket.scope.get("subprotocols", [])
    try:
        claims = read_pass(offered[1] if len(offered) == 2 and offered[0] == PROTOCOL else "")
        room = store.room(claims["path"])
    except (PermissionError, ValueError, KeyError):
        await websocket.close(code=4403)
        return
    await websocket.accept(subprotocol=PROTOCOL)
    client = Client(websocket, {"name": claims["name"], "login": claims["login"]}, can_write=bool(claims.get("write")))
    room.join(client)

    async def push():
        while message := await client.queue.get():
            await websocket.send_bytes(message)
        await websocket.close(code=4409)

    sender = asyncio.create_task(push())
    try:
        async with asyncio.timeout(claims["exp"] - time.time()):
            while True:
                message = await websocket.receive_bytes()
                if message:
                    room.receive(client, message)
    except TimeoutError:
        with contextlib.suppress(RuntimeError):
            await websocket.close(code=4401)
    except WebSocketDisconnect:
        pass
    finally:
        sender.cancel()
        room.leave(client)


async def image(request) -> Response:
    """Read an image a canvas shows, or store one dropped on it."""
    try:
        claims = _bearer(request)
        room = store.room(claims["path"])
        if request.method == "GET":
            wanted = request.query_params.get("path", "")
            shown = {node.get("file") for node in canvas_doc.export(room.doc)["nodes"]}
            if wanted not in shown:
                return Response(status_code=404)
            target = store.resolve(wanted, tuple(IMAGE_TYPES))
            if not target.is_file():
                return Response(status_code=404)
            headers = {"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"}
            return Response(target.read_bytes(), media_type=IMAGE_TYPES[target.suffix.lower()], headers=headers)
        if not claims.get("write"):
            raise PermissionError("Read only")
        name = PurePosixPath(request.query_params.get("name", "image.png"))
        if name.suffix.lower() not in IMAGE_TYPES:
            return JSONResponse({"error": "type"}, status_code=415)
        content = bytearray()
        async for chunk in request.stream():
            content += chunk
            if len(content) > IMAGE_LIMIT:
                return JSONResponse({"error": "size"}, status_code=413)
        stem = re.sub(r"[^\w-]+", "-", name.stem).strip("-")[:60] or "image"
        folder = PurePosixPath(claims["path"]).parent / "images"
        path = str(folder / f"{stem}-{secrets.token_hex(3)}{name.suffix.lower()}")
        write_atomic(store.resolve(path, tuple(IMAGE_TYPES)), bytes(content))
        room.authors[claims["login"]] = {"name": claims["name"], "login": claims["login"]}
        store.to_commit(room, path)
        return JSONResponse({"path": path})
    except (PermissionError, ValueError):
        return Response(status_code=403)


async def record_changed(request) -> Response:
    """Odoo reports that a field shown by zones changed on a record."""
    body = await request.body()
    if not hmac.compare_digest(_signature(body), request.headers.get("x-usl-signature", "")):
        return Response(status_code=403)
    event = json.loads(body)
    if abs(time.time() - event["at"]) > 60:
        return Response(status_code=403)
    moved = {}
    for path in event["paths"]:
        try:
            field = None if path == event.get("origin") else event["field"]
            moved[path] = await store.follow(path, event["model"], event["id"], field, event["value"])
        except (ValueError, OSError):
            _logger.exception("Canvas %s could not follow a change made in Odoo", path)
    return JSONResponse({"moved": moved})


async def health(request) -> Response:
    return JSONResponse({"status": "ok"})


@contextlib.asynccontextmanager
async def lifespan(app):
    task = asyncio.create_task(store.run())
    yield
    task.cancel()
    await store.close()


store = Store(Path(os.environ["USL_KNOWLEDGE_ROOT"]), Path(os.environ["USL_KNOWLEDGE_STATE"]))
app = Starlette(
    routes=[
        WebSocketRoute("/live", live),
        Route("/image", image, methods=["GET", "POST"]),
        Route("/records/changed", record_changed, methods=["POST"]),
        Route("/healthz", health),
    ],
    middleware=[Middleware(CORSMiddleware, allow_origins=ORIGINS, allow_methods=["GET", "POST"], allow_headers=["Authorization", "Content-Type"])],
    lifespan=lifespan,
)
