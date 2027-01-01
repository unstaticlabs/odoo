"""USL Knowledge live service: shared canvases and notes over WebSocket, files in Git.

Odoo decides who may open one and signs a short-lived pass. This service asks
Odoo whether a pass is genuine; it holds no key, no account and no business data.
"""

from __future__ import annotations

import asyncio
import contextlib
import http.client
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

import canvas_doc
import pictures
from repositories import Repositories
from reports import Reports
from rooms import CLOSE_AGAIN, CLOSE_EXPIRED, IMAGE_TYPES, PASS, Client, Conflict, Store, is_note, json_message, write_atomic

_logger = logging.getLogger("usl.knowledge.live")
ODOO = os.environ["USL_KNOWLEDGE_ODOO_URL"].rstrip("/")
ORIGINS = [origin for origin in os.environ.get("USL_KNOWLEDGE_ALLOWED_ORIGINS", "").split(",") if origin]
PROTOCOL = "usl-knowledge"
IMAGE_LIMIT = 20 * 1024 * 1024
# How long the pass of a reading lasts, as Odoo signs it (`NOTICE_SECONDS`): it tells when Odoo signed it.
READING = 60

# What Odoo said of each pass, and when. It is asked again after this many seconds, not for every
# image: a person who loses access stops reading and writing within a minute.
ASK_AGAIN = 30
passes: dict[str, tuple[dict, float]] = {}
shown_files: dict[tuple[str, str], set[str]] = {}
reading_versions = asyncio.Lock()


def _call_odoo(name: str, params: dict, timeout: int):
    call = json.dumps({"jsonrpc": "2.0", "method": "call", "params": params}, ensure_ascii=False).encode()
    request = urllib.request.Request(f"{ODOO}/usl_knowledge/{name}", call, {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as answer:
            said = json.load(answer)
    except http.client.HTTPException as error:
        raise OSError("Odoo stopped in the middle of its answer") from error
    if "error" in said:
        raise OSError("Odoo could not answer")
    return said.get("result")


def _ask_odoo(token: str) -> dict | None:
    return _call_odoo("pass", {"token": token}, 10)


def _tell_odoo(key: str, notes: list[dict]) -> dict | None:
    return _call_odoo("notes", {"token": key, "notes": notes}, 60)


async def read_pass(token: str, audience: str = "canvas") -> dict:
    claims, asked = passes.get(token, (None, 0))
    if token and time.time() - asked >= ASK_AGAIN:
        if claims:
            # The images that a page wants meanwhile do not ask as well.
            passes[token] = (claims, time.time())
        try:
            claims = await asyncio.to_thread(_ask_odoo, token)
        except (OSError, ValueError):
            # Odoo restarts, for instance: what it said holds until the pass expires.
            if not claims:
                raise
        for old in [known for known, (said, _) in passes.items() if said["exp"] <= time.time() or known == token]:
            del passes[old]
        if claims:
            passes[token] = (claims, time.time())
    if not claims or claims.get("aud") != audience or claims["exp"] <= time.time():
        raise PermissionError("Invalid or expired pass")
    return claims


async def file_pass(token: str) -> dict:
    """Read a pass for a canvas or a note, unless that file has moved since: Odoo gives another one."""
    claims = await read_pass(token)
    if store.left(claims["path"], claims["exp"] - PASS):
        raise PermissionError("The file moved")
    return claims


async def _bearer(request) -> dict:
    return await file_pass(request.headers.get("authorization", "").removeprefix("Bearer "))


async def live(websocket) -> None:
    offered = websocket.scope.get("subprotocols", [])
    token = offered[1] if len(offered) == 2 and offered[0] == PROTOCOL else ""
    try:
        claims = await file_pass(token)
        room = store.room(claims["path"])
    except (OSError, ValueError, KeyError):
        # Also when Odoo does not answer: the editor asks for a new pass and retries.
        await websocket.close(code=4403)
        return
    await websocket.accept(subprotocol=PROTOCOL)
    client = Client(websocket, {"name": claims["name"], "login": claims["login"]}, can_write=bool(claims.get("write")))
    room.join(client)

    async def push():
        while (message := await client.queue.get()) and isinstance(message, bytes):
            await websocket.send_bytes(message)
        await websocket.close(code=message or CLOSE_AGAIN)

    async def ask_again(life):
        while True:
            await asyncio.sleep(ASK_AGAIN)
            try:
                await read_pass(token)
            except PermissionError:
                return life.reschedule(0)
            except (OSError, ValueError):
                # Odoo does not answer: it is asked again later.
                continue

    sender, asker = asyncio.create_task(push()), None
    try:
        async with asyncio.timeout(claims["exp"] - time.time()) as life:
            asker = asyncio.create_task(ask_again(life))
            while True:
                message = await websocket.receive_bytes()
                if message:
                    room.receive(client, message)
    except TimeoutError:
        with contextlib.suppress(RuntimeError):
            await websocket.close(code=CLOSE_EXPIRED)
    except WebSocketDisconnect:
        pass
    finally:
        sender.cancel()
        asker and asker.cancel()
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


async def image_name(path: str, wanted: str, version: str | None) -> str | None:
    """The file of an image, as a canvas or a note names it."""
    if is_note(path):
        if version:
            async with reading_versions:
                return await store.find_then(path, version, wanted)
        return await asyncio.to_thread(store.find_file, path, wanted)
    # The first folder is the project's: a card cannot open another project's image.
    # A vault may keep it deeper, and Obsidian then names the folders above it.
    project, parts = PurePosixPath(path).parts[0], PurePosixPath(wanted).parts
    if project not in parts:
        return None
    shown = await shown_then(path, version) if version else store.room(path).files()
    return "/".join(parts[parts.index(project):]) if wanted in shown else None


async def image(request) -> Response:
    """Read an image of a canvas or a note, or store one dropped on it."""
    try:
        claims = await _bearer(request)
        room = store.room(claims["path"])
        if request.method == "GET":
            version = request.query_params.get("version")
            if not (name := await image_name(claims["path"], request.query_params.get("path", ""), version)):
                return Response(status_code=404)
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
    """The versions of a canvas or a note, or what one of them holds."""
    try:
        path, version = (await _bearer(request))["path"], request.query_params.get("version")
        skip = max(0, int(request.query_params.get("from", 0)))
        return JSONResponse(await (store.version(path, version) if version else store.versions(path, skip)))
    except (PermissionError, ValueError):
        return Response(status_code=403)
    except (RuntimeError, OSError):
        _logger.exception("The versions of a file cannot be read")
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
        reports.renew(claims.get("key"))
        return JSONResponse(await repositories.follow(claims["repositories"]))
    except (PermissionError, ValueError):
        return Response(status_code=403)


async def move(request) -> Response:
    """Odoo gives a canvas or a note another path, and changes the links to it."""
    try:
        claims = await read_pass((await request.body()).decode(), "move")
        source, target = claims["from"], claims["to"]
        await store.move(source, target, claims.get("edits", []), claims.get("apart", []), claims.get("new", False))
        if await request.is_disconnected():
            store.not_told(source, target)
        return JSONResponse({"moved": True})
    except Conflict as error:
        return JSONResponse({"error": str(error)}, status_code=409)
    except (PermissionError, ValueError):
        return Response(status_code=403)
    except (RuntimeError, OSError):
        _logger.exception("A file cannot move")
        return Response(status_code=503)


async def read(request) -> Response:
    """Odoo reads a canvas as people see it now, also what they did not save yet. Nothing changes.

    Odoo checked who asks and signs a pass for this alone: no other route takes it, and this
    one takes no other pass. A canvas that nobody has open stays closed.
    """
    try:
        claims = await read_pass((await request.body()).decode(), "read")
        path, signed = claims["path"], claims["exp"] - READING
        if PurePosixPath(path).suffix != ".canvas":
            raise ValueError("Not a canvas")
        store.resolve(path)
    except (OSError, ValueError, KeyError, TypeError):
        return Response(status_code=403)
    if store.left(path, signed):
        # Odoo gives another place soon: a reading here would find nothing, or another file.
        return JSONResponse({"error": "moved"}, status_code=409)
    try:
        data, problem = await store.look(path)
    except OSError:
        _logger.exception("A canvas cannot be read")
        return Response(status_code=503)
    if store.left(path, signed):
        # It moved while it was read.
        return JSONResponse({"error": "moved"}, status_code=409)
    # With what the pages say of its file: `unreadable`, or None.
    return JSONResponse({**canvas_doc.shown(data), "problem": problem})


async def health(request) -> Response:
    return JSONResponse({"status": "ok"})


@contextlib.asynccontextmanager
async def lifespan(app):
    await store.prepare()
    repositories.load()
    reports.load()
    tasks = [asyncio.create_task(work) for work in (store.run(), repositories.run(), reports.run(), pictures.prepare(store.root, store.state_root / "pictures"))]
    yield
    for task in tasks:
        task.cancel()
    pictures.stop()
    await store.close()


store = Store(Path(os.environ["USL_KNOWLEDGE_ROOT"]), Path(os.environ["USL_KNOWLEDGE_STATE"]))
repositories = Repositories(store)
reports = Reports(store, _tell_odoo, repositories.leaving, repositories.stays)
app = Starlette(
    routes=[
        WebSocketRoute("/live", live),
        Route("/image", image, methods=["GET", "POST"]),
        Route("/history", history),
        Route("/records/changed", record_changed, methods=["POST"]),
        Route("/repositories", follow_repositories, methods=["POST"]),
        Route("/move", move, methods=["POST"]),
        Route("/read", read, methods=["POST"]),
        Route("/healthz", health),
    ],
    middleware=[Middleware(CORSMiddleware, allow_origins=ORIGINS, allow_methods=["GET", "POST"], allow_headers=["Authorization", "Content-Type"])],
    lifespan=lifespan,
)
