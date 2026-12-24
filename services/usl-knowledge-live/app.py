"""USL Knowledge live service: shared canvases over WebSocket, files in Git.

Odoo decides who may open a canvas and signs a short-lived pass. This service asks
Odoo whether a pass is genuine; it holds no key, no account and no business data.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.responses import JSONResponse, Response
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocketDisconnect

import pictures
from repositories import Repositories
from rooms import IMAGE_TYPES, Client, Store, json_message, write_atomic

_logger = logging.getLogger("usl.knowledge.live")
ODOO = os.environ["USL_KNOWLEDGE_ODOO_URL"].rstrip("/")
ORIGINS = [origin for origin in os.environ.get("USL_KNOWLEDGE_ALLOWED_ORIGINS", "").split(",") if origin]
PROTOCOL = "usl-knowledge"
IMAGE_LIMIT = 20 * 1024 * 1024

# Passes Odoo has confirmed. Odoo is asked once per pass, not once per image.
passes: dict[str, dict] = {}
shown_files: dict[tuple[str, str], set[str]] = {}
reading_versions = asyncio.Lock()


def _ask_odoo(token: str) -> dict | None:
    call = json.dumps({"jsonrpc": "2.0", "method": "call", "params": {"token": token}}).encode()
    request = urllib.request.Request(f"{ODOO}/usl_knowledge/pass", call, {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=10) as answer:
        return json.load(answer).get("result")


async def read_pass(token: str, audience: str = "canvas") -> dict:
    claims = passes.get(token)
    if claims is None and token:
        claims = await asyncio.to_thread(_ask_odoo, token)
        if claims:
            for old in [known for known, said in passes.items() if said["exp"] <= time.time()]:
                del passes[old]
            passes[token] = claims
    if not claims or claims.get("aud") != audience or claims["exp"] <= time.time():
        raise PermissionError("Invalid or expired pass")
    return claims


async def _bearer(request) -> dict:
    return await read_pass(request.headers.get("authorization", "").removeprefix("Bearer "))


async def live(websocket) -> None:
    offered = websocket.scope.get("subprotocols", [])
    try:
        claims = await read_pass(offered[1] if len(offered) == 2 and offered[0] == PROTOCOL else "")
        room = store.room(claims["path"])
    except (OSError, ValueError, KeyError):
        # Also when Odoo does not answer: the editor asks for a new pass and retries.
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


async def shown_then(path: str, version: str) -> set[str]:
    """The files an earlier version shows. A page asks for its images all at once; a version never changes."""
    async with reading_versions:
        if (path, version) not in shown_files:
            files = {node.get("file") for node in (await store.version(path, version))["nodes"]}
            if len(shown_files) >= 50:
                shown_files.clear()
            shown_files[path, version] = files
        return shown_files[path, version]


async def image(request) -> Response:
    """Read an image a canvas shows, or store one dropped on it."""
    try:
        claims = await _bearer(request)
        room = store.room(claims["path"])
        if request.method == "GET":
            wanted = request.query_params.get("path", "")
            # The first folder is the project's: a card cannot open another project's image.
            # A vault may keep it deeper, and Obsidian then names the folders above it.
            project, parts = PurePosixPath(claims["path"]).parts[0], PurePosixPath(wanted).parts
            if project not in parts:
                return Response(status_code=404)
            version = request.query_params.get("version")
            shown = await shown_then(claims["path"], version) if version else room.files()
            if wanted not in shown:
                return Response(status_code=404)
            name = "/".join(parts[parts.index(project):])
            try:
                target = store.resolve(name, tuple(IMAGE_TYPES))
            except ValueError:
                # In a hidden folder, for instance: this page never gets it, and stops waiting for it.
                return Response(status_code=404)
            content = None
            if version:
                # One after the other: a page asks for all of them at once.
                async with reading_versions:
                    content = await store.then(name, version)
            # An image may arrive after the first version that shows it.
            if content is None and not target.is_file():
                return Response(status_code=404)
            kind, small = IMAGE_TYPES[target.suffix.lower()], None
            if (size := int(request.query_params.get("size", 0))) in pictures.SIZES:
                small = await pictures.smaller(store.state_root / "pictures", content or target, size)
            if small:
                content, kind = small, "image/webp"
            elif content is None:
                content = target.read_bytes()
            # Without the small version it asked for, the page may ask again soon.
            headers = {"Cache-Control": f"private, max-age={60 if size and not small else 3600}", "X-Content-Type-Options": "nosniff"}
            return Response(content, media_type=kind, headers=headers)
        if not claims.get("write"):
            raise PermissionError("Read only")
        # The editor chose the name: it already shows the image, sent or not.
        path = request.query_params.get("path", "")
        folder = PurePosixPath(claims["path"]).parent / "images"
        if not re.fullmatch(r"[\w-]{1,90}\.\w+", PurePosixPath(path).name) or PurePosixPath(path).parent != folder:
            raise ValueError("Unexpected path")
        target = store.resolve(path, tuple(IMAGE_TYPES))
        content = bytearray()
        async for chunk in request.stream():
            content += chunk
            if len(content) > IMAGE_LIMIT:
                return JSONResponse({"error": "size"}, status_code=413)
        if target.exists() and target.read_bytes() != content:
            return Response(status_code=409)
        write_atomic(target, bytes(content))
        room.authors[claims["login"]] = {"name": claims["name"], "login": claims["login"]}
        store.to_commit(room, path)
        room.broadcast(json_message({"type": "image", "path": path}))
        return JSONResponse({"path": path})
    except (PermissionError, ValueError):
        return Response(status_code=403)
    except urllib.error.URLError:
        return Response(status_code=503)
    except (RuntimeError, OSError):
        _logger.exception("An image cannot be read or stored")
        return Response(status_code=503)


async def history(request) -> Response:
    """The versions of a canvas, or what one of them holds."""
    try:
        path, version = (await _bearer(request))["path"], request.query_params.get("version")
        skip = max(0, int(request.query_params.get("from", 0)))
        return JSONResponse(await (store.version(path, version) if version else store.versions(path, skip)))
    except (PermissionError, ValueError):
        return Response(status_code=403)
    except (RuntimeError, OSError):
        _logger.exception("The versions of a canvas cannot be read")
        return Response(status_code=503)


async def record_changed(request) -> Response:
    """Odoo reports that a field shown by zones changed on a record."""
    try:
        event = await read_pass((await request.body()).decode(), "change")
    except (OSError, ValueError):
        return Response(status_code=403)
    moved = {}
    for path in event["paths"]:
        try:
            still = path in event["still"]
            moved[path] = await store.follow(path, event["model"], event["id"], event["field"], event["value"], event["at"], still=still)
        except (ValueError, OSError):
            _logger.exception("Canvas %s could not follow a change made in Odoo", path)
    return JSONResponse({"moved": moved})


async def follow_repositories(request) -> Response:
    """Odoo gives its list of Git repositories, and learns how each one does."""
    try:
        claims = await read_pass((await request.body()).decode(), "repositories")
        return JSONResponse(await repositories.follow(claims["repositories"]))
    except (PermissionError, ValueError):
        return Response(status_code=403)


async def health(request) -> Response:
    return JSONResponse({"status": "ok"})


@contextlib.asynccontextmanager
async def lifespan(app):
    await store.prepare()
    repositories.load()
    tasks = [asyncio.create_task(work) for work in (store.run(), repositories.run(), pictures.prepare(store.root, store.state_root / "pictures"))]
    yield
    for task in tasks:
        task.cancel()
    pictures.stop()
    await store.close()


store = Store(Path(os.environ["USL_KNOWLEDGE_ROOT"]), Path(os.environ["USL_KNOWLEDGE_STATE"]))
repositories = Repositories(store)
app = Starlette(
    routes=[
        WebSocketRoute("/live", live),
        Route("/image", image, methods=["GET", "POST"]),
        Route("/history", history),
        Route("/records/changed", record_changed, methods=["POST"]),
        Route("/repositories", follow_repositories, methods=["POST"]),
        Route("/healthz", health),
    ],
    middleware=[Middleware(CORSMiddleware, allow_origins=ORIGINS, allow_methods=["GET", "POST"], allow_headers=["Authorization", "Content-Type"])],
    lifespan=lifespan,
)
